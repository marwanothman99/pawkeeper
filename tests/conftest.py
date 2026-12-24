"""Shared fixtures: a fresh database per test, seeded via domain creators."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from pawkeeper.billing import add_invoice_line, create_invoice, issue_invoice
from pawkeeper.cli import main as cli_main
from pawkeeper.clinical import open_visit
from pawkeeper.errors import ValidationError
from pawkeeper.migrations import MIGRATIONS
from pawkeeper.quality import run_quality
from pawkeeper.registry import create_animal, create_owner, create_room, create_staff
from pawkeeper.scheduling import book_appointment
from pawkeeper.store import Store
from pawkeeper.surgery import schedule_case, update_checklist
from pawkeeper.surgery_lifecycle import advance_case
from pawkeeper.surgery_procedures import create_procedure
from pawkeeper.transfer import export_entity
from pawkeeper.transfer_import import import_entity

ACTOR = "reception"
# Shared CLI argv for creating the fixture veterinarian.
STAFF_ADD = (
    "staff",
    "add",
    "--name",
    "Grace",
    "--role",
    "veterinarian",
    "--email",
    "grace@example.com",
)


def merged(values: dict[str, object], overrides: dict[str, object]) -> dict[str, object]:
    """A test helper's default arguments with its overrides applied."""
    return {**values, **overrides}


def actor_values(_overrides: dict[str, object] | None = None, **extra: object) -> dict[str, object]:
    """A test helper's default arguments, acted by the fixture actor.

    ``_overrides`` wins over the defaults, as ``{**defaults,
    **overrides}`` did, without duplicate-keyword errors when an
    override replaces a default.
    """
    return {"actor": ACTOR, **extra, **(_overrides or {})}


@pytest.fixture()
def store(tmp_path: Path) -> Iterator[Store]:
    with Store(tmp_path / "pawkeeper.db") as opened:
        yield opened


@pytest.fixture()
def clinic(store: Store) -> dict[str, int]:
    """One owner, animal, veterinarian, nurse and room, ready to book."""
    owner = create_owner(store, actor=ACTOR, full_name="Ada Lovelace", email="ada@example.com")
    animal = create_animal(
        store,
        actor=ACTOR,
        owner_id=owner["id"],
        name="Biscuit",
        species="dog",
        sex="female",
        neutered=True,
        weight_grams=8200,
    )
    vet = create_staff(
        store,
        actor=ACTOR,
        full_name="Grace Hopper",
        role="veterinarian",
        email="grace@example.com",
    )
    nurse = create_staff(
        store,
        actor=ACTOR,
        full_name="Alan Turing",
        role="nurse",
        email="alan@example.com",
    )
    room = create_room(store, actor=ACTOR, name="Consult 1", kind="consult")
    return {
        "owner_id": owner["id"],
        "animal_id": animal["id"],
        "veterinarian_id": vet["id"],
        "nurse_id": nurse["id"],
        "room_id": room["id"],
    }


def issued_invoice(
    store: Store, owner_id: int, lines: list[tuple[str, str]], *, creator: str = ACTOR
) -> int:
    """An issued invoice for an owner, one line per (description, price)."""
    invoice = create_invoice(store, actor=creator, owner_id=owner_id)
    for description, price in lines:
        add_invoice_line(
            store,
            actor=creator,
            invoice_id=invoice["id"],
            description=description,
            unit_price=price,
        )
    issue_invoice(store, actor="manager", invoice_id=invoice["id"])
    return invoice["id"]


def book_clinic_appointment(
    store: Store,
    clinic: dict[str, int],
    *,
    starts_at: str = "2026-01-05T10:00:00Z",
    duration_minutes: int = 30,
    reason: str = "limp",
) -> dict[str, object]:
    """The fixture clinic's standard booking, shared across test modules."""
    return book_appointment(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=clinic["veterinarian_id"],
        room_id=clinic["room_id"],
        starts_at=starts_at,
        duration_minutes=duration_minutes,
        reason=reason,
    )


def open_clinic_visit(
    store: Store,
    clinic: dict[str, int],
    appointment_id: int,
    *,
    started_at: str = "2026-01-05T10:05:00Z",
    complaint: str = "limp",
) -> dict[str, object]:
    return open_visit(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=clinic["veterinarian_id"],
        started_at=started_at,
        presenting_complaint=complaint,
        appointment_id=appointment_id,
    )


@pytest.fixture()
def theatre(store: Store, clinic: dict[str, int]) -> dict[str, int]:
    """The clinic plus a surgery theatre, second surgeon and a procedure."""
    room = create_room(store, actor=ACTOR, name="Theatre 1", kind="surgery")
    surgeon2 = create_staff(
        store,
        actor=ACTOR,
        full_name="Edsger Dijkstra",
        role="veterinarian",
        email="edsger@example.com",
    )
    create_procedure(store, actor=ACTOR, code="SPAY", name="Spay", typical_duration_minutes=60)
    return {**clinic, "theatre_id": room["id"], "surgeon2_id": surgeon2["id"]}


def schedule_surgery_case(
    store: Store, theatre: dict[str, int], **overrides: object
) -> dict[str, object]:
    """The fixture theatre's standard case, shared across surgery tests."""
    values: dict[str, object] = {
        "actor": ACTOR,
        "animal_id": theatre["animal_id"],
        "procedure_code": "SPAY",
        "surgeon_id": theatre["veterinarian_id"],
        "anaesthetist_id": theatre["nurse_id"],
        "theatre_room_id": theatre["theatre_id"],
        "starts_at": "2026-02-01T09:00:00Z",
    }
    return schedule_case(store, **merged(values, overrides))  # type: ignore[arg-type]


def complete_surgery_checklist(store: Store, case_id: int) -> None:
    update_checklist(
        store,
        actor=ACTOR,
        case_id=case_id,
        fasting_confirmed=True,
        consent_signed=True,
        bloodwork_done=True,
    )


def advance_surgery(store: Store, case_id: int, *statuses: str) -> None:
    for status in statuses:
        advance_case(store, actor=ACTOR, case_id=case_id, new_status=status)


def run_cli_as(db: Path, actor: str, *argv: str) -> int:
    """Run the real CLI against ``db`` as ``actor``; returns exit code."""
    return cli_main(["--db", str(db), "--actor", actor, *argv])


def ok_cli_as(db: Path, actor: str, *argv: str) -> None:
    assert run_cli_as(db, actor, *argv) == 0, argv


def ok_json_as(db: Path, actor: str, capsys: pytest.CaptureFixture[str], *argv: str) -> object:
    capsys.readouterr()
    assert cli_main(["--db", str(db), "--actor", actor, "--json", *argv]) == 0
    return json.loads(capsys.readouterr().out)


def err_cli_as(
    db: Path, actor: str, capsys: pytest.CaptureFixture[str], *argv: str
) -> tuple[int, str]:
    """Run the CLI expecting failure; returns (exit code, stderr)."""
    capsys.readouterr()
    code = run_cli_as(db, actor, *argv)
    return code, capsys.readouterr().err


def create_second_animal(store: Store, clinic: dict[str, int]) -> dict[str, object]:
    """Miso the cat, same owner as the fixture animal."""
    return create_animal(
        store, actor=ACTOR, owner_id=clinic["owner_id"], name="Miso", species="cat"
    )


def create_inactive_veterinarian(store: Store) -> dict[str, object]:
    """A veterinarian who has left; booking work for them must refuse."""
    return create_staff(
        store,
        actor=ACTOR,
        full_name="Former Vet",
        role="veterinarian",
        email="former@example.com",
        active=False,
    )


def assert_export_only(store: Store, tmp_path: Path, entities: tuple[str, ...]) -> None:
    """Each entity exports its one row and refuses to import it back."""
    for entity in entities:
        out = tmp_path / f"{entity}.json"
        result = export_entity(store, entity=entity, export_format="json", out_path=str(out))
        assert result["rows"] == 1
        assert json.loads(out.read_text(encoding="utf-8"))[0]["id"] == 1
        with pytest.raises(ValidationError, match="not importable"):
            import_entity(store, actor=ACTOR, entity=entity, import_format="json", in_path=str(out))


def seed_cli_clinic(db: Path, *, animal_weight_grams: int | None = None) -> None:
    """Owner 1, animal 1 and veterinarian 1 through the real CLI."""
    ok_cli_as(db, ACTOR, "init")
    ok_cli_as(db, ACTOR, "owner", "add", "--name", "Ada", "--email", "ada@example.com")
    animal = ["animal", "add", "--owner-id", "1", "--name", "Biscuit", "--species", "dog"]
    if animal_weight_grams is not None:
        animal += ["--weight-grams", str(animal_weight_grams)]
    ok_cli_as(db, ACTOR, *animal)
    ok_cli_as(db, ACTOR, *STAFF_ADD)


def initialized_cli_db(tmp_path: Path, *, actor: str = ACTOR) -> Path:
    """A fresh clinic database path, initialised through the real CLI."""
    db = tmp_path / "clinic.db"
    ok_cli_as(db, actor, "init")
    return db


def seeded_cli_db(tmp_path: Path, *, animal_weight_grams: int | None = None) -> Path:
    """A fresh clinic database path, seeded through the real CLI."""
    db = tmp_path / "clinic.db"
    seed_cli_clinic(db, animal_weight_grams=animal_weight_grams)
    return db


def database_at_schema(path: Path, version: int) -> sqlite3.Connection:
    """A database as an older build left it, open for raw seeding.

    Applies migrations up to ``version`` with the same rebuild pragmas
    Store uses, so upgrade tests start from a faithful old schema.
    """
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.execute("PRAGMA legacy_alter_table = ON")
    for migration_version, script in MIGRATIONS:
        if migration_version > version:
            break
        connection.executescript(script)
        connection.execute(f"PRAGMA user_version = {migration_version}")
    return connection


def seed_legacy_invoice_reminder(
    connection: sqlite3.Connection, stamp: str, *, with_payment: bool = False
) -> None:
    """Owner 1, issued invoice 1 and its reminder, as an old build left them."""
    rows = [
        (
            "INSERT INTO owners (id, full_name, email, created_at)"
            " VALUES (1, 'Ada', 'ada@example.com', ?)",
            (stamp,),
        ),
        (
            "INSERT INTO invoices (id, owner_id, status, created_by, created_at)"
            " VALUES (1, 1, 'issued', 'reception', ?)",
            (stamp,),
        ),
        (
            "INSERT INTO reminders (id, kind, entity, entity_id, owner_id, due_at, message,"
            " dedupe_key, created_at) VALUES (1, 'invoice', 'invoice', 1, 1, ?,"
            " 'Invoice 1 has an outstanding balance', 'invoice:1:2026-01-01', ?)",
            (stamp, stamp),
        ),
    ]
    if with_payment:
        rows.append(
            (
                "INSERT INTO payments (id, invoice_id, amount_cents, method, reference,"
                " recorded_by, paid_at, created_at) VALUES (1, 1, 500, 'card', 'txn-1',"
                " 'cashier', ?, ?)",
                (stamp, stamp),
            )
        )
    for sql, params in rows:
        connection.execute(sql, params)
    connection.commit()
    connection.close()


def seed_legacy_rows(
    connection: sqlite3.Connection, rows: list[tuple[str, tuple[object, ...]]]
) -> None:
    """Raw rows as an old build left them; commits and closes."""
    for sql, params in rows:
        connection.execute(sql, params)
    connection.commit()
    connection.close()


def seed_legacy_owner(connection: sqlite3.Connection) -> None:
    """Owner 1 as an old build left her, for upgrade tests; closes."""
    connection.execute(
        "INSERT INTO owners (id, full_name, email, created_at)"
        " VALUES (1, 'Ada', 'ada@example.com', '2026-01-01T00:00:00Z')"
    )
    connection.commit()
    connection.close()


def table_names(store: Store) -> set[str]:
    return {
        row[0]
        for row in store.connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


QUALITY_AS_OF = "2026-06-01T12:00:00Z"


def quality_findings(
    store: Store, code: str, *, as_of: str = QUALITY_AS_OF
) -> list[dict[str, object]]:
    """Findings for one quality check at a fixed instant, for assertions."""
    result = run_quality(store, as_of=as_of, checks=[code])
    return list(result["findings"])


def raw_sql(store: Store, sql: str, params: tuple[object, ...] = ()) -> None:
    """Write a state the domain refuses, for corruption-detection tests.

    Call sites name why the state cannot be seeded through creators.
    """
    store.connection.execute(sql, params)


def insert_overlapping_appointment(store: Store, clinic: dict[str, int]) -> None:
    """A booked appointment clashing with the 10:00 clinic booking.

    Booking refuses overlaps on vet, room and animal, so the clash
    can only be written raw - which is what quality checks detect.
    """
    raw_sql(
        store,
        "INSERT INTO appointments (animal_id, veterinarian_id, room_id, starts_at,"
        " ends_at, reason, status, created_at) VALUES (?, ?, ?, ?, ?, 'clash',"
        " 'booked', ?)",
        (
            clinic["animal_id"],
            clinic["veterinarian_id"],
            clinic["room_id"],
            "2026-05-01T10:15:00Z",
            "2026-05-01T10:45:00Z",
            "2026-05-01T09:00:00Z",
        ),
    )
