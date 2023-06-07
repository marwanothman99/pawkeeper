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
