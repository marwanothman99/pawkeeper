"""Store locking, migration splitting and backup validation regressions."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from vetora.backup import backup_database, restore_database
from vetora.errors import StorageError, ValidationError
from vetora.registry import create_owner
from vetora.store import Store, _statements


def test_second_writer_gets_typed_storage_error_not_traceback(tmp_path: Path) -> None:
    path = tmp_path / "clinic.db"
    with Store(path) as first, Store(path, busy_timeout_ms=50) as second:
        with first.transaction():
            create_owner(first, actor="reception", full_name="Ada", email="ada@example.com")
            with pytest.raises(StorageError), second.transaction():
                pass  # pragma: no cover - BEGIN IMMEDIATE refuses first
        # Once the first writer commits, the second proceeds normally.
        with second.transaction():
            create_owner(second, actor="reception", full_name="Bo", email="bo@example.com")
        rows = second.connection.execute("SELECT COUNT(*) FROM owners").fetchone()
        assert int(rows[0]) == 2


def test_migration_splitter_keeps_semicolons_inside_literals() -> None:
    script = "CREATE TABLE notes (body TEXT DEFAULT 'a;b');\n" "INSERT INTO notes VALUES ('x;y');\n"
    statements = _statements(script)
    assert len(statements) == 2
    connection = sqlite3.connect(":memory:")
    for statement in statements:
        connection.execute(statement)
    assert connection.execute("SELECT body FROM notes").fetchone()[0] == "x;y"


def test_restore_refuses_backup_missing_a_late_table(store: Store, tmp_path: Path) -> None:
    backup = tmp_path / "backup.db"
    backup_database(store, out_path=str(backup))
    connection = sqlite3.connect(backup)
    connection.execute("DROP TABLE payments")
    connection.commit()
    connection.close()
    with pytest.raises(ValidationError, match="payments"):
        restore_database(database_path=str(tmp_path / "restored.db"), backup_path=str(backup))


def test_failed_migration_rolls_back_and_reports_storage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import vetora.store as store_module

    broken = ((1, "CREATE TABLE t (id INTEGER); INSERT INTO missing VALUES (1);"),)
    monkeypatch.setattr(store_module, "MIGRATIONS", broken)
    with pytest.raises(StorageError, match="migration 1 failed"):
        Store(tmp_path / "broken.db")


def test_newer_schema_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "future.db"
    with Store(path):
        pass
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA user_version = 999")
    connection.commit()
    connection.close()
    with pytest.raises(StorageError, match="newer than this build"):
        Store(path)


def test_fresh_database_reaches_latest_schema_version(tmp_path: Path) -> None:
    from vetora.migrations import MIGRATIONS
    from vetora.migrations_communications import COMMUNICATIONS_MIGRATIONS
    from vetora.migrations_controlled import CONTROLLED_MIGRATIONS
    from vetora.migrations_early import EARLY_MIGRATIONS
    from vetora.migrations_insurance import INSURANCE_MIGRATIONS
    from vetora.migrations_late import LATE_MIGRATIONS
    from vetora.migrations_network import NETWORK_MIGRATIONS
    from vetora.migrations_payroll import PAYROLL_MIGRATIONS
    from vetora.migrations_procurement import PROCUREMENT_MIGRATIONS
    from vetora.migrations_services import SERVICES_MIGRATIONS
    from vetora.migrations_surgery import SURGERY_MIGRATIONS

    # Era modules partition the sequence with no gap or overlap, so the
    # assembled order Store applies is exactly 1..latest.
    assert [version for version, _ in EARLY_MIGRATIONS] == list(range(1, len(EARLY_MIGRATIONS) + 1))
    late_end = len(EARLY_MIGRATIONS) + len(LATE_MIGRATIONS)
    assert [version for version, _ in LATE_MIGRATIONS] == list(
        range(len(EARLY_MIGRATIONS) + 1, late_end + 1)
    )
    network_end = late_end + len(NETWORK_MIGRATIONS)
    assert [version for version, _ in NETWORK_MIGRATIONS] == list(
        range(late_end + 1, network_end + 1)
    )
    insurance_end = network_end + len(INSURANCE_MIGRATIONS)
    assert [version for version, _ in INSURANCE_MIGRATIONS] == list(
        range(network_end + 1, insurance_end + 1)
    )
    surgery_end = insurance_end + len(SURGERY_MIGRATIONS)
    assert [version for version, _ in SURGERY_MIGRATIONS] == list(
        range(insurance_end + 1, surgery_end + 1)
    )
    controlled_end = surgery_end + len(CONTROLLED_MIGRATIONS)
    assert [version for version, _ in CONTROLLED_MIGRATIONS] == list(
        range(surgery_end + 1, controlled_end + 1)
    )
    services_end = controlled_end + len(SERVICES_MIGRATIONS)
    assert [version for version, _ in SERVICES_MIGRATIONS] == list(
        range(controlled_end + 1, services_end + 1)
    )
    communications_end = services_end + len(COMMUNICATIONS_MIGRATIONS)
    assert [version for version, _ in COMMUNICATIONS_MIGRATIONS] == list(
        range(services_end + 1, communications_end + 1)
    )
    procurement_end = communications_end + len(PROCUREMENT_MIGRATIONS)
    assert [version for version, _ in PROCUREMENT_MIGRATIONS] == list(
        range(communications_end + 1, procurement_end + 1)
    )
    assert [version for version, _ in PAYROLL_MIGRATIONS] == list(
        range(procurement_end + 1, len(MIGRATIONS) + 1)
    )
    with Store(tmp_path / "fresh.db") as store:
        assert store.schema_version == MIGRATIONS[-1][0]


def test_existing_database_upgrades_through_late_migrations(tmp_path: Path) -> None:
    from vetora.migrations import MIGRATIONS
    from vetora.migrations_early import EARLY_MIGRATIONS

    # Simulate a database created by an older build: only the early era
    # applied, with live data that must survive the upgrade untouched.
    path = tmp_path / "old.db"
    connection = sqlite3.connect(path)
    for version, script in EARLY_MIGRATIONS:
        connection.executescript(script)
        connection.execute(f"PRAGMA user_version = {version}")
    connection.execute(
        "INSERT INTO owners (full_name, email, created_at) VALUES (?, ?, ?)",
        ("Ada", "ada@example.com", "2026-01-01T00:00:00Z"),
    )
    connection.commit()
    connection.close()

    with Store(path) as store:
        assert store.schema_version == MIGRATIONS[-1][0]
        owner = store.connection.execute(
            "SELECT full_name FROM owners WHERE email = ?", ("ada@example.com",)
        ).fetchone()
        assert owner[0] == "Ada"
        # Tables from the late era exist after the upgrade.
        tables = {
            row[0]
            for row in store.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert {"waitlist_entries", "lab_orders", "reminders"} <= tables


def test_expected_tables_replays_rebuild_renames_and_drops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A table rebuild (rename aside, create replacement, drop old) must
    # not leave the temporary name in the set a backup is held to.
    import vetora.backup as backup_module

    scripts = (
        (1, "CREATE TABLE rooms (id INTEGER); CREATE TABLE scratch (id INTEGER);"),
        (
            2,
            "ALTER TABLE rooms RENAME TO rooms_old;"
            " CREATE TABLE rooms (id INTEGER, branch_id INTEGER);"
            " DROP TABLE rooms_old; DROP TABLE scratch;",
        ),
    )
    monkeypatch.setattr(backup_module, "MIGRATIONS", scripts)
    assert backup_module._expected_tables(1) == {"rooms", "scratch"}
    assert backup_module._expected_tables(2) == {"rooms"}


def test_wal_sidecars_are_tightened_on_open(tmp_path: Path) -> None:
    import os
    import stat

    path = tmp_path / "clinic.db"
    with Store(path) as store:
        create_owner(store, actor="reception", full_name="Ada", email="ada@example.com")
        for suffix in ("", "-wal", "-shm"):
            sidecar = Path(f"{path}{suffix}")
            assert sidecar.exists(), suffix
            assert stat.S_IMODE(os.stat(sidecar).st_mode) == 0o600, suffix


def test_store_refuses_a_directory_instead_of_chmodding_it(tmp_path: Path) -> None:
    directory = tmp_path / "not-a-database"
    directory.mkdir()
    before = directory.stat().st_mode
    with pytest.raises(StorageError, match="not a regular file"):
        Store(directory)
    assert directory.stat().st_mode == before
