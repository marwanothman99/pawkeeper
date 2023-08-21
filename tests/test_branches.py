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
