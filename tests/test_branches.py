"""Multi-branch operations: migration, branch rules and transfers.

Seeded through domain creators wherever the domain can express the
state; the pre-branch upgrade test seeds raw rows because it simulates
a database written by the previous release, before branches existed.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from vetora.migrations import MIGRATIONS
from vetora.store import Store

ACTOR = "manager"
STAMP = "2026-01-01T00:00:00Z"


def _pre_branch_database(path: Path) -> None:
    """A v0.16.1-era database (schema 14) with live data in every table
    migration 15 rebuilds or backfills."""
    connection = sqlite3.connect(path)
    for version, script in MIGRATIONS:
        if version <= 14:
            connection.executescript(script)
            connection.execute(f"PRAGMA user_version = {version}")
    rows = [
        ("INSERT INTO owners VALUES (1, 'Ada', 'ada@example.com', NULL, NULL, ?)", (STAMP,)),
        (
            "INSERT INTO animals VALUES (1, 1, 'Biscuit', 'dog', NULL, 'female', 1,"
            " NULL, NULL, 8200, ?)",
            (STAMP,),
        ),
        (
            "INSERT INTO staff VALUES (1, 'Grace', 'veterinarian', 'grace@example.com', 1, ?)",
            (STAMP,),
        ),
        ("INSERT INTO rooms VALUES (1, 'Consult 1', 'consult', ?)", (STAMP,)),
        (
            "INSERT INTO appointments VALUES (1, 1, 1, 1, '2026-01-05T10:00:00Z',"
            " '2026-01-05T10:30:00Z', 'check', 'booked', ?)",
            (STAMP,),
        ),
        ("INSERT INTO kennels VALUES (1, 'Ward A', 2, NULL, 0, ?)", (STAMP,)),
        (
            "INSERT INTO boarding_stays VALUES (1, 1, 1, '2026-01-06T09:00:00Z',"
            " '2026-01-08T09:00:00Z', 'reserved', NULL, NULL, NULL, NULL, ?)",
            (STAMP,),
        ),
        ("INSERT INTO medicines VALUES (1, 'AMOX', 'Amoxicillin', 'tablets', 0, 5, ?)", (STAMP,)),
        (
            "INSERT INTO medicine_batches VALUES (1, 1, 'L1', '2027-06-01', 40, ?)",
            (STAMP,),
        ),
        (
            "INSERT INTO stock_movements VALUES (1, 1, 'receive', 40, 40, 'delivery',"
            " 'reception', NULL, NULL, NULL, ?)",
            (STAMP,),
        ),
        (
            "INSERT INTO stock_counts VALUES (1, '2026-01-02', 'completed', 'reception',"
            " 'reception', ?, ?)",
            (STAMP, STAMP),
        ),
    ]
    for sql, params in rows:
        connection.execute(sql, params)
    connection.commit()
    connection.close()


def test_upgrade_from_pre_branch_database_backfills_main_branch(tmp_path: Path) -> None:
    path = tmp_path / "clinic.db"
    _pre_branch_database(path)
    with Store(path) as store:
        assert store.schema_version == MIGRATIONS[-1][0] == 15
        connection = store.connection
        main = connection.execute("SELECT id, code, name, status, is_main FROM branches").fetchall()
        assert [tuple(row) for row in main] == [(1, "MAIN", "Main branch", "active", 1)]
        # Every pre-existing row survived with its id and now sits at MAIN.
        for table in ("staff", "rooms", "kennels", "medicine_batches", "stock_counts"):
            rows = connection.execute(f"SELECT id, branch_id FROM {table}").fetchall()  # noqa: S608
            assert [tuple(row) for row in rows] == [(1, 1)], table
        assert connection.execute("SELECT COUNT(*) FROM appointments").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM boarding_stays").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM stock_movements").fetchone()[0] == 1
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        # Room names are unique per branch now, not globally.
        connection.execute(
            "INSERT INTO branches (id, code, name, created_at) VALUES (2, 'NORTH', 'North', ?)",
            (STAMP,),
        )
        connection.execute(
            "INSERT INTO rooms (branch_id, name, kind, created_at)"
            " VALUES (2, 'Consult 1', 'consult', ?)",
            (STAMP,),
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO rooms (branch_id, name, kind, created_at)"
                " VALUES (1, 'Consult 1', 'surgery', ?)",
                (STAMP,),
            )


def test_fresh_database_starts_with_main_branch(store: Store) -> None:
    rows = store.connection.execute("SELECT code, is_main, status FROM branches").fetchall()
    assert [tuple(row) for row in rows] == [("MAIN", 1, "active")]


def test_branch_lifecycle_and_code_rules(store: Store) -> None:
    from vetora.branches import (
        activate_branch,
        create_branch,
        deactivate_branch,
        list_branches,
        resolve_branch,
    )
    from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError

    north = create_branch(
        store,
        actor=ACTOR,
        code="north",
        name="Northgate",
        address="1 High Street",
        timezone="Europe/London",
    )
    assert north["code"] == "NORTH"  # codes normalise to upper case
    assert north["status"] == "active" and north["is_main"] is False
    assert [b["code"] for b in list_branches(store)] == ["MAIN", "NORTH"]
    assert resolve_branch(store, None)["code"] == "MAIN"
    assert resolve_branch(store, "north")["id"] == north["id"]
    with pytest.raises(ConflictError, match="NORTH"):
        create_branch(store, actor=ACTOR, code="NORTH", name="Again")
    with pytest.raises(ValidationError, match="branch code"):
        create_branch(store, actor=ACTOR, code="bad code!", name="Bad")
    with pytest.raises(ValidationError, match="timezone"):
        create_branch(store, actor=ACTOR, code="SOUTH", name="South", timezone="GMT+2 please")
    with pytest.raises(NotFoundError, match="SOUTH"):
        resolve_branch(store, "SOUTH")
    with pytest.raises(InvalidStateError, match="main branch cannot be deactivated"):
        deactivate_branch(store, actor=ACTOR, ref="MAIN")
    inactive = deactivate_branch(store, actor=ACTOR, ref="NORTH")
    assert inactive["status"] == "inactive" and inactive["deactivated_at"] is not None
    with pytest.raises(InvalidStateError, match="already inactive"):
        deactivate_branch(store, actor=ACTOR, ref="NORTH")
    with pytest.raises(InvalidStateError, match="inactive"):
        resolve_branch(store, "NORTH", require_active=True)
    assert activate_branch(store, actor=ACTOR, ref="NORTH")["status"] == "active"
    assert [b["code"] for b in list_branches(store, status="inactive")] == []


def test_branch_cli_text_json_and_exit_codes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    from vetora.cli import main

    db = str(tmp_path / "clinic.db")
    assert main(["--db", db, "init"]) == 0
    capsys.readouterr()
    argv = ["--db", db, "--actor", ACTOR, "--json", "branch", "add"]
    assert main([*argv, "--code", "NORTH", "--name", "Northgate"]) == 0
    created = json.loads(capsys.readouterr().out)
    assert created["code"] == "NORTH" and created["timezone"] == "UTC"
    # Duplicate code is a negative answer (1); a malformed code is
    # unusable input (2); an unknown branch is not found (1).
    assert main([*argv, "--code", "NORTH", "--name", "Again"]) == 1
    assert json.loads(capsys.readouterr().err)["error"] == "conflict"
    assert main([*argv, "--code", "bad code", "--name", "Bad"]) == 2
    assert json.loads(capsys.readouterr().err)["error"] == "validation_error"
    assert main(["--db", db, "branch", "show", "SOUTH"]) == 1
    assert "not_found" in capsys.readouterr().err
    assert main(["--db", db, "branch", "list"]) == 0
    listing = capsys.readouterr().out
    assert "code=MAIN" in listing and "code=NORTH" in listing
    assert main(["--db", db, "--actor", ACTOR, "branch", "deactivate", "NORTH"]) == 0
    assert "status=inactive" in capsys.readouterr().out


def _north_clinic(store: Store) -> dict[str, int]:
    """A second branch with its own veterinarian and a same-named room."""
    from vetora.branches import create_branch
    from vetora.registry import create_room, create_staff

    branch = create_branch(store, actor=ACTOR, code="NORTH", name="Northgate")
    vet = create_staff(
        store,
        actor=ACTOR,
        full_name="Nina North",
        role="veterinarian",
        email="nina@example.com",
        branch="NORTH",
    )
    room = create_room(store, actor=ACTOR, name="Consult 1", kind="consult", branch="NORTH")
    return {"branch_id": branch["id"], "veterinarian_id": vet["id"], "room_id": room["id"]}


def test_room_names_unique_per_branch_and_staff_home_branch(
    store: Store, clinic: dict[str, int]
) -> None:
    from vetora.branches import deactivate_branch
    from vetora.errors import ConflictError, InvalidStateError
    from vetora.registry import create_room, create_staff, list_rooms, list_staff

    north = _north_clinic(store)
    # The fixture room is also "Consult 1", at MAIN: same name, two sites.
    assert [room["branch_code"] for room in list_rooms(store)] == ["MAIN", "NORTH"]
    assert [room["id"] for room in list_rooms(store, branch="NORTH")] == [north["room_id"]]
    with pytest.raises(ConflictError, match="NORTH already has a room named Consult 1"):
        create_room(store, actor=ACTOR, name="Consult 1", kind="surgery", branch="NORTH")
    assert [member["branch_code"] for member in list_staff(store, branch="MAIN")] == [
        "MAIN",
        "MAIN",
    ]
    deactivate_branch(store, actor=ACTOR, ref="NORTH")
    with pytest.raises(InvalidStateError, match="inactive"):
        create_room(store, actor=ACTOR, name="Consult 2", kind="consult", branch="NORTH")
    with pytest.raises(InvalidStateError, match="inactive"):
        create_staff(
            store,
            actor=ACTOR,
            full_name="Late Joiner",
            role="nurse",
            email="late@example.com",
            branch="NORTH",
        )


def test_appointment_room_must_match_veterinarian_home_branch(
    store: Store, clinic: dict[str, int]
) -> None:
    from vetora.branches import deactivate_branch
    from vetora.errors import InvalidStateError, ValidationError
    from vetora.scheduling import book_appointment, list_appointments
    from vetora.waitlist import add_waitlist_entry

    north = _north_clinic(store)
    booking = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "starts_at": "2099-01-05T10:00:00Z",
        "duration_minutes": 30,
        "reason": "annual check",
    }
    # MAIN veterinarian in a NORTH room, and the mirror image, both refuse.
    with pytest.raises(ValidationError, match="based at branch MAIN"):
        book_appointment(
            store,
            veterinarian_id=clinic["veterinarian_id"],
            room_id=north["room_id"],
            **booking,
        )
    with pytest.raises(ValidationError, match="based at branch NORTH"):
        book_appointment(
            store,
            veterinarian_id=north["veterinarian_id"],
            room_id=clinic["room_id"],
            **booking,
        )
    appointment = book_appointment(
        store, veterinarian_id=north["veterinarian_id"], room_id=north["room_id"], **booking
    )
    assert appointment["branch_code"] == "NORTH"
    assert [row["id"] for row in list_appointments(store, branch="NORTH")] == [appointment["id"]]
    assert list_appointments(store, branch="MAIN") == []
    # A waitlist preference pair that could never book refuses up front.
    with pytest.raises(ValidationError, match="based at branch MAIN"):
        add_waitlist_entry(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            earliest_at="2099-01-06T09:00:00Z",
            latest_at="2099-01-06T17:00:00Z",
            reason="check",
            veterinarian_id=clinic["veterinarian_id"],
            room_id=north["room_id"],
        )
    # The future NORTH appointment blocks deactivating NORTH.
    with pytest.raises(InvalidStateError, match="1 future appointment"):
        deactivate_branch(store, actor=ACTOR, ref="NORTH")


def test_kennels_and_stays_are_branch_scoped(store: Store, clinic: dict[str, int]) -> None:
    from vetora.boarding import create_kennel, list_kennels, list_stays, reserve_stay
    from vetora.branches import create_branch, deactivate_branch
    from vetora.errors import ConflictError, InvalidStateError
    from vetora.reporting import occupancy

    _north_clinic(store)
    main_kennel = create_kennel(store, actor=ACTOR, name="Ward A", capacity=2)
    north_kennel = create_kennel(store, actor=ACTOR, name="Ward A", capacity=1, branch="NORTH")
    assert main_kennel["branch_code"] == "MAIN" and north_kennel["branch_code"] == "NORTH"
    with pytest.raises(ConflictError, match="NORTH already has a kennel named Ward A"):
        create_kennel(store, actor=ACTOR, name="Ward A", capacity=1, branch="NORTH")
    assert [k["id"] for k in list_kennels(store, branch="NORTH")] == [north_kennel["id"]]
    stay = reserve_stay(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        kennel_id=north_kennel["id"],
        starts_at="2099-02-01T09:00:00Z",
        ends_at="2099-02-03T09:00:00Z",
    )
    assert stay["branch_code"] == "NORTH"
    assert [row["id"] for row in list_stays(store, branch="NORTH")] == [stay["id"]]
    assert list_stays(store, branch="MAIN") == []
    present = occupancy(store, on_date="2099-02-02", branch="NORTH")
    assert [(row["branch_code"], row["animals_present"]) for row in present] == [("NORTH", 1)]
    with pytest.raises(InvalidStateError, match="1 active boarding stay"):
        deactivate_branch(store, actor=ACTOR, ref="NORTH")
    # A kennel at a branch deactivated while empty refuses new stays.
    create_branch(store, actor=ACTOR, code="SOUTH", name="Southfield")
    south_kennel = create_kennel(store, actor=ACTOR, name="Ward A", capacity=1, branch="SOUTH")
    deactivate_branch(store, actor=ACTOR, ref="SOUTH")
    with pytest.raises(InvalidStateError, match="inactive"):
        reserve_stay(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            kennel_id=south_kennel["id"],
            starts_at="2099-03-01T09:00:00Z",
            ends_at="2099-03-02T09:00:00Z",
        )


def test_stock_is_branch_scoped_and_dispense_follows_the_visit(
    store: Store, clinic: dict[str, int]
) -> None:
    from vetora.clinical import open_visit
    from vetora.errors import InvalidStateError, NotFoundError, ValidationError
    from vetora.inventory import create_medicine, get_medicine
    from vetora.scheduling import book_appointment, change_status
    from vetora.stock import apply_movement, dispense, receive_stock
    from vetora.stock_ledger import list_batches

    north = _north_clinic(store)
    create_medicine(store, actor=ACTOR, sku="AMOX", name="Amoxicillin", unit="tablets")
    receive = {"actor": ACTOR, "sku": "AMOX", "lot": "L1", "expires_on": "2028-06-01"}
    receive_stock(store, quantity=10, **receive)
    receive_stock(store, quantity=7, branch="NORTH", **receive)
    # The same lot at two sites is two batches; totals scope by branch.
    assert get_medicine(store, "AMOX")["quantity_on_hand"] == 17
    assert get_medicine(store, "AMOX", branch="NORTH")["quantity_on_hand"] == 7
    assert [(b["branch_code"], b["quantity_on_hand"]) for b in list_batches(store, sku="AMOX")] == [
        ("MAIN", 10),
        ("NORTH", 7),
    ]
    # No branch and no visit means MAIN, and MAIN stock cannot cover 11
    # even though the network holds 17.
    with pytest.raises(InvalidStateError, match="at branch MAIN"):
        dispense(store, actor=ACTOR, sku="AMOX", quantity=11, animal_id=clinic["animal_id"])
    # A visit from a NORTH appointment dispenses from NORTH by default.
    appointment = book_appointment(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=north["veterinarian_id"],
        room_id=north["room_id"],
        starts_at="2099-01-05T10:00:00Z",
        duration_minutes=30,
        reason="check",
    )
    change_status(store, actor=ACTOR, appointment_id=appointment["id"], new_status="checked_in")
    visit = open_visit(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=north["veterinarian_id"],
        appointment_id=appointment["id"],
        started_at="2099-01-05T10:05:00Z",
        presenting_complaint="limping",
    )
    with pytest.raises(ValidationError, match="was at branch NORTH, not MAIN"):
        dispense(
            store,
            actor=ACTOR,
            sku="AMOX",
            quantity=2,
            animal_id=clinic["animal_id"],
            visit_id=visit["id"],
            branch="MAIN",
        )
    result = dispense(
        store,
        actor=ACTOR,
        sku="AMOX",
        quantity=2,
        animal_id=clinic["animal_id"],
        visit_id=visit["id"],
    )
    assert result["branch_code"] == "NORTH"
    assert get_medicine(store, "AMOX", branch="NORTH")["quantity_on_hand"] == 5
    assert get_medicine(store, "AMOX", branch="MAIN")["quantity_on_hand"] == 10
    # The verified grade finding: a missing batch is a typed error.
    with store.transaction(), pytest.raises(NotFoundError, match="batch 999"):
        apply_movement(
            store,
            batch_id=999,
            kind="adjust",
            delta=1,
            reason="probe",
            actor=ACTOR,
            witness=None,
        )


def _stocked_network(store: Store) -> None:
    from vetora.inventory import create_medicine
    from vetora.stock import receive_stock

    _north_clinic(store)
    create_medicine(store, actor=ACTOR, sku="AMOX", name="Amoxicillin", unit="tablets")
    receive_stock(store, actor=ACTOR, sku="AMOX", lot="L2", expires_on="2028-06-01", quantity=50)
    receive_stock(store, actor=ACTOR, sku="AMOX", lot="L1", expires_on="2027-12-01", quantity=20)


def test_transfer_moves_stock_fefo_with_both_sides_audited(store: Store) -> None:
    from vetora.errors import InvalidStateError, ValidationError
    from vetora.inventory import get_medicine
    from vetora.stock_ledger import list_batches, movement_history
    from vetora.stock_transfer import transfer_stock

    _stocked_network(store)
    result = transfer_stock(
        store, actor=ACTOR, sku="AMOX", quantity=25, from_branch="MAIN", to_branch="NORTH"
    )
    # FEFO: all 20 of the earlier-expiring L1, then 5 of L2.
    assert [(m["lot"], m["quantity"], m["expires_on"]) for m in result["movements"]] == [
        ("L1", 20, "2027-12-01"),
        ("L2", 5, "2028-06-01"),
    ]
    assert get_medicine(store, "AMOX", branch="MAIN")["quantity_on_hand"] == 45
    assert get_medicine(store, "AMOX", branch="NORTH")["quantity_on_hand"] == 25
    north_batches = list_batches(store, sku="AMOX", branch="NORTH")
    assert [(b["lot"], b["quantity_on_hand"]) for b in north_batches] == [("L1", 20), ("L2", 5)]
    kinds = [(m["branch_code"], m["kind"]) for m in movement_history(store, sku="AMOX")]
    assert kinds[:4] == [
        ("NORTH", "transfer_in"),
        ("MAIN", "transfer_out"),
        ("NORTH", "transfer_in"),
        ("MAIN", "transfer_out"),
    ]
    audits = store.connection.execute(
        "SELECT action, entity_id FROM audit_log WHERE entity = 'branch'"
        " AND action LIKE 'transfer%' ORDER BY id"
    ).fetchall()
    assert [tuple(row) for row in audits] == [("transfer_out", 1), ("transfer_in", 2)]
    with pytest.raises(ValidationError, match="both branch MAIN"):
        transfer_stock(
            store, actor=ACTOR, sku="AMOX", quantity=1, from_branch="MAIN", to_branch="main"
        )
    with pytest.raises(InvalidStateError, match="cannot transfer 46"):
        transfer_stock(
            store, actor=ACTOR, sku="AMOX", quantity=46, from_branch="MAIN", to_branch="NORTH"
        )
    assert get_medicine(store, "AMOX", branch="MAIN")["quantity_on_hand"] == 45


def test_transfer_refuses_expired_and_controlled_without_witness(store: Store) -> None:
    from vetora.errors import InvalidStateError, ValidationError
    from vetora.inventory import create_medicine
    from vetora.stock import receive_stock
    from vetora.stock_transfer import transfer_stock

    _north_clinic(store)
    create_medicine(store, actor=ACTOR, sku="KETA", name="Ketamine", unit="vials", controlled=True)
    receive_stock(
        store,
        actor=ACTOR,
        sku="KETA",
        lot="K1",
        expires_on="2027-01-01",
        quantity=10,
        witness="nurse-jo",
    )
    with pytest.raises(ValidationError, match="witness is required"):
        transfer_stock(
            store, actor=ACTOR, sku="KETA", quantity=3, from_branch="MAIN", to_branch="NORTH"
        )
    with pytest.raises(ValidationError, match="witness must differ"):
        transfer_stock(
            store,
            actor=ACTOR,
            sku="KETA",
            quantity=3,
            from_branch="MAIN",
            to_branch="NORTH",
            witness=ACTOR,
        )
    # On a date after expiry the stock is unusable and cannot move.
    with pytest.raises(InvalidStateError, match="expired stock never transfers"):
        transfer_stock(
            store,
            actor=ACTOR,
            sku="KETA",
            quantity=3,
            from_branch="MAIN",
            to_branch="NORTH",
            witness="nurse-jo",
            on_date="2027-06-01",
        )
    moved = transfer_stock(
        store,
        actor=ACTOR,
        sku="KETA",
        quantity=3,
        from_branch="MAIN",
        to_branch="NORTH",
        witness="nurse-jo",
        on_date="2026-06-01",
    )
    assert moved["movements"][0]["to_balance_after"] == 3


def test_transfer_is_atomic_when_a_movement_fails(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    import vetora.stock_transfer as transfer_module
    from vetora.inventory import get_medicine
    from vetora.stock_ledger import movement_history

    _stocked_network(store)
    real_apply = transfer_module.apply_movement
    calls = {"count": 0}

    def fail_on_destination(*args: object, **kwargs: object) -> dict[str, object]:
        calls["count"] += 1
        if calls["count"] == 2:
            raise RuntimeError("simulated crash landing the transfer")
        return real_apply(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(transfer_module, "apply_movement", fail_on_destination)
    with pytest.raises(RuntimeError, match="simulated crash"):
        transfer_module.transfer_stock(
            store, actor=ACTOR, sku="AMOX", quantity=25, from_branch="MAIN", to_branch="NORTH"
        )
    # Neither side moved and no movement rows survived the rollback.
    assert get_medicine(store, "AMOX", branch="MAIN")["quantity_on_hand"] == 70
    assert get_medicine(store, "AMOX", branch="NORTH")["quantity_on_hand"] == 0
    assert {m["kind"] for m in movement_history(store, sku="AMOX")} == {"receive"}


def test_stock_counts_run_per_branch(store: Store) -> None:
    from vetora.branches import deactivate_branch
    from vetora.errors import InvalidStateError
    from vetora.inventory import get_medicine
    from vetora.stock import receive_stock
    from vetora.stock_counts import (
        complete_stock_count,
        list_stock_counts,
        record_counted_quantity,
        start_stock_count,
        stock_count_lines,
    )

    _stocked_network(store)
    receive_stock(
        store,
        actor=ACTOR,
        sku="AMOX",
        lot="L1",
        expires_on="2027-12-01",
        quantity=8,
        branch="NORTH",
    )
    main_count = start_stock_count(store, actor=ACTOR, counted_on="2026-12-22")
    north_count = start_stock_count(store, actor=ACTOR, counted_on="2026-12-22", branch="NORTH")
    assert main_count["branch_code"] == "MAIN" and north_count["branch_code"] == "NORTH"
    assert main_count["lines"] == 2 and north_count["lines"] == 1
    with pytest.raises(InvalidStateError, match="still open at branch NORTH"):
        start_stock_count(store, actor=ACTOR, counted_on="2026-12-22", branch="NORTH")
    with pytest.raises(InvalidStateError, match="open stock count"):
        deactivate_branch(store, actor=ACTOR, ref="NORTH")
    # Recording lot L1 against the NORTH count touches only NORTH's L1.
    record_counted_quantity(
        store, actor=ACTOR, count_id=north_count["id"], sku="AMOX", lot="L1", quantity=6
    )
    lines = stock_count_lines(store, count_id=north_count["id"])
    assert [(line["branch_code"], line["variance"]) for line in lines] == [("NORTH", -2)]
    complete_stock_count(store, actor=ACTOR, count_id=north_count["id"])
    assert get_medicine(store, "AMOX", branch="NORTH")["quantity_on_hand"] == 6
    assert get_medicine(store, "AMOX", branch="MAIN")["quantity_on_hand"] == 70
    assert [c["id"] for c in list_stock_counts(store, branch="MAIN")] == [main_count["id"]]


def test_branch_summary_counts_and_revenue_attribution(
    store: Store, clinic: dict[str, int]
) -> None:
    from vetora.billing import add_invoice_line, create_invoice, issue_invoice
    from vetora.boarding import create_kennel, reserve_stay
    from vetora.branches import branch_summary
    from vetora.errors import ValidationError
    from vetora.payments import record_payment
    from vetora.scheduling import book_appointment

    north = _north_clinic(store)
    from vetora.inventory import create_medicine
    from vetora.stock import receive_stock

    create_medicine(store, actor=ACTOR, sku="AMOX", name="Amoxicillin", unit="tablets")
    receive_stock(
        store,
        actor=ACTOR,
        sku="AMOX",
        lot="L1",
        expires_on="2028-06-01",
        quantity=9,
        branch="NORTH",
    )
    appointment = book_appointment(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=north["veterinarian_id"],
        room_id=north["room_id"],
        starts_at="2026-02-05T10:00:00Z",
        duration_minutes=30,
        reason="check",
    )
    kennel = create_kennel(store, actor=ACTOR, name="Ward A", capacity=1, branch="NORTH")
    reserve_stay(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        kennel_id=kennel["id"],
        starts_at="2026-02-06T09:00:00Z",
        ends_at="2026-02-08T09:00:00Z",
    )

    def paid_invoice(amount: str, **links: int) -> None:
        invoice = create_invoice(
            store, actor="creator", owner_id=None if links else clinic["owner_id"], **links
        )
        add_invoice_line(
            store,
            actor="creator",
            invoice_id=invoice["id"],
            description="Consultation",
            quantity=1,
            unit_price=amount,
        )
        issue_invoice(store, actor="issuer", invoice_id=invoice["id"])
        record_payment(
            store,
            actor="cashier",
            invoice_id=invoice["id"],
            amount=amount,
            method="card",
            paid_at="2026-02-05T11:00:00Z",
        )

    paid_invoice("45.00", appointment_id=int(appointment["id"]))
    paid_invoice("10.00")  # tied to nothing: unattributed, not MAIN's
    summary = branch_summary(store, from_date="2026-02-01", to_date="2026-02-28")
    by_code = {row["code"]: row for row in summary["branches"]}
    assert by_code["NORTH"]["appointments"] == 1
    assert by_code["NORTH"]["boarding_stays"] == 1
    assert by_code["NORTH"]["rooms"] == 1 and by_code["NORTH"]["staff"] == 1
    assert by_code["NORTH"]["kennels"] == 1 and by_code["NORTH"]["stock_units"] == 9
    assert by_code["NORTH"]["revenue_cents"] == 4500
    assert by_code["NORTH"]["revenue"] == "45.00"
    assert by_code["MAIN"]["revenue_cents"] == 0
    assert summary["unattributed_revenue_cents"] == 1000
    # Outside the period the appointment and revenue fall away.
    march = branch_summary(store, from_date="2026-03-01", to_date="2026-03-31")
    assert {row["code"]: row["appointments"] for row in march["branches"]} == {
        "MAIN": 0,
        "NORTH": 0,
    }
    with pytest.raises(ValidationError, match="both --from and --to"):
        branch_summary(store, from_date="2026-02-01")
    from vetora.reporting import utilisation_report

    utilisation = utilisation_report(store, from_date="2026-02-01", to_date="2026-02-28")
    assert {row["branch_code"] for row in utilisation["by_room"]} == {"MAIN", "NORTH"}
    assert {row["branch_code"] for row in utilisation["by_kennel"]} == {"NORTH"}
    assert {row["branch_code"] for row in utilisation["by_veterinarian"]} == {"MAIN", "NORTH"}


def test_branches_round_trip_through_export_import_and_health(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    import json

    from vetora.health import health_report
    from vetora.registry import list_rooms
    from vetora.transfer import export_entity, export_snapshot
    from vetora.transfer_import import import_entity

    north = _north_clinic(store)
    branches_path = tmp_path / "branches.json"
    result = export_entity(
        store, entity="branches", export_format="json", out_path=str(branches_path)
    )
    assert result["rows"] == 2
    exported = json.loads(branches_path.read_text(encoding="utf-8"))
    assert [row["code"] for row in exported] == ["MAIN", "NORTH"]
    rooms_path = tmp_path / "rooms.json"
    export_entity(store, entity="rooms", export_format="json", out_path=str(rooms_path))
    exported_rooms = json.loads(rooms_path.read_text(encoding="utf-8"))
    assert {row["branch_id"] for row in exported_rooms} == {1, north["branch_id"]}
    snapshot = export_snapshot(store, out_path=str(tmp_path / "snapshot.json"))
    assert snapshot["rows"]["branches"] == 2
    counts = health_report(store)["counts"]
    assert counts["branches"] == 2 and counts["kennels"] == 0

    # Import into a fresh database: MAIN already exists there (reported
    # as a failed row, not silently merged), NORTH and its room land.
    with Store(tmp_path / "fresh.db") as fresh:
        imported = import_entity(
            fresh,
            actor=ACTOR,
            entity="branches",
            import_format="json",
            in_path=str(branches_path),
        )
        assert imported["imported"] == 1 and imported["failed"] == 1
        assert imported["errors"][0]["row"] == 1
        rooms = import_entity(
            fresh,
            actor=ACTOR,
            entity="rooms",
            import_format="json",
            in_path=str(rooms_path),
        )
        assert rooms["imported"] == 2 and rooms["failed"] == 0
        assert [room["branch_code"] for room in list_rooms(fresh)] == ["MAIN", "NORTH"]
