"""Store locking, migration splitting and backup validation regressions."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

from pawkeeper.backup import backup_database, restore_database
from pawkeeper.errors import StorageError, ValidationError
from pawkeeper.registry import create_owner
from pawkeeper.store import Store, _statements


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


@pytest.mark.skipif(
    sys.version_info < (3, 11),
    reason="Python 3.10 sqlite3 rejects multi-statement strings",
)
def test_failed_migration_rolls_back_and_reports_storage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pawkeeper.store as store_module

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
    from pawkeeper.migrations import MIGRATIONS
    from pawkeeper.migrations_behaviour import BEHAVIOUR_MIGRATIONS
    from pawkeeper.migrations_breeding import BREEDING_MIGRATIONS
    from pawkeeper.migrations_chronic import CHRONIC_MIGRATIONS
    from pawkeeper.migrations_communications import COMMUNICATIONS_MIGRATIONS
    from pawkeeper.migrations_complaints import COMPLAINT_MIGRATIONS
    from pawkeeper.migrations_controlled import CONTROLLED_MIGRATIONS
    from pawkeeper.migrations_cpd import CPD_MIGRATIONS
    from pawkeeper.migrations_credit import CREDIT_MIGRATIONS
    from pawkeeper.migrations_dental import DENTAL_MIGRATIONS
    from pawkeeper.migrations_early import EARLY_MIGRATIONS
    from pawkeeper.migrations_end_of_life import END_OF_LIFE_MIGRATIONS
    from pawkeeper.migrations_equipment import EQUIPMENT_MIGRATIONS
    from pawkeeper.migrations_estimates import ESTIMATES_MIGRATIONS
    from pawkeeper.migrations_fluid_therapy import FLUID_THERAPY_MIGRATIONS
    from pawkeeper.migrations_health_plans import HEALTH_PLAN_MIGRATIONS
    from pawkeeper.migrations_home_visits import HOME_VISITS_MIGRATIONS
    from pawkeeper.migrations_hospital import HOSPITAL_MIGRATIONS
    from pawkeeper.migrations_imaging import IMAGING_MIGRATIONS
    from pawkeeper.migrations_insurance import INSURANCE_MIGRATIONS
    from pawkeeper.migrations_late import LATE_MIGRATIONS
    from pawkeeper.migrations_network import NETWORK_MIGRATIONS
    from pawkeeper.migrations_payroll import PAYROLL_MIGRATIONS
    from pawkeeper.migrations_pharmacy import PHARMACY_MIGRATIONS
    from pawkeeper.migrations_procurement import PROCUREMENT_MIGRATIONS
    from pawkeeper.migrations_services import SERVICES_MIGRATIONS
    from pawkeeper.migrations_surgery import SURGERY_MIGRATIONS
    from pawkeeper.migrations_travel import TRAVEL_MIGRATIONS
    from pawkeeper.migrations_triage import TRIAGE_MIGRATIONS
    from pawkeeper.migrations_wellness import WELLNESS_MIGRATIONS

    # Era modules partition the sequence with no gap or overlap, so the
    # assembled order Store applies is exactly 1..latest.
    eras = (
        EARLY_MIGRATIONS,
        LATE_MIGRATIONS,
        NETWORK_MIGRATIONS,
        INSURANCE_MIGRATIONS,
        SURGERY_MIGRATIONS,
        CONTROLLED_MIGRATIONS,
        SERVICES_MIGRATIONS,
        COMMUNICATIONS_MIGRATIONS,
        PROCUREMENT_MIGRATIONS,
        PAYROLL_MIGRATIONS,
        DENTAL_MIGRATIONS,
        CHRONIC_MIGRATIONS,
        WELLNESS_MIGRATIONS,
        HOSPITAL_MIGRATIONS,
        BREEDING_MIGRATIONS,
        BEHAVIOUR_MIGRATIONS,
        HOME_VISITS_MIGRATIONS,
        END_OF_LIFE_MIGRATIONS,
        IMAGING_MIGRATIONS,
        TRIAGE_MIGRATIONS,
        PHARMACY_MIGRATIONS,
        ESTIMATES_MIGRATIONS,
        EQUIPMENT_MIGRATIONS,
        CPD_MIGRATIONS,
        HEALTH_PLAN_MIGRATIONS,
        COMPLAINT_MIGRATIONS,
        TRAVEL_MIGRATIONS,
        FLUID_THERAPY_MIGRATIONS,
        CREDIT_MIGRATIONS,
    )
    expected = 1
    for era in eras:
        versions = [version for version, _ in era]
        assert versions == list(range(expected, expected + len(era)))
        expected += len(era)
    assert expected - 1 == MIGRATIONS[-1][0] == 46
    with Store(tmp_path / "fresh.db") as store:
        assert store.schema_version == MIGRATIONS[-1][0]


def test_existing_database_upgrades_through_late_migrations(tmp_path: Path) -> None:
    from pawkeeper.migrations import MIGRATIONS
    from pawkeeper.migrations_early import EARLY_MIGRATIONS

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
    import pawkeeper.backup as backup_module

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


@pytest.mark.skipif(sys.platform == "win32", reason="Unix file permissions")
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
