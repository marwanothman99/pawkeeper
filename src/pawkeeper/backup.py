"""Backup and restore of the whole database file.

Backups use SQLite's online backup API, so they are consistent even
while the database is in WAL mode, and are created ``0600`` like the
database itself. Restore validates the candidate first - integrity,
schema version this build can read, expected tables - and only then
replaces the live file; a bad backup never destroys a good database.
"""

from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import quote

from pawkeeper.errors import StorageError, ValidationError
from pawkeeper.migrations import MIGRATIONS
from pawkeeper.store import Store

# Table-shape statements in migration scripts, in order. A rebuild
# renames the old table aside, creates its replacement and drops the
# old one; deriving the expected set must replay that sequence rather
# than collect every CREATE TABLE name ever mentioned.
_TABLE_SHAPE = re.compile(
    r"CREATE TABLE (?:IF NOT EXISTS )?(\w+)"
    r"|DROP TABLE (?:IF EXISTS )?(\w+)"
    r"|ALTER TABLE (\w+) RENAME TO (\w+)"
)


def _expected_tables(version: int) -> set[str]:
    """Tables a backup at ``version`` must contain, from the migrations.

    Deriving the set from the migration scripts means a new table is
    validated automatically, and an older backup is only held to the
    tables its own schema version created.
    """
    tables: set[str] = set()
    for migration_version, script in MIGRATIONS:
        if migration_version > version:
            continue
        for created, dropped, renamed_from, renamed_to in _TABLE_SHAPE.findall(script):
            if created:
                tables.add(created)
            elif dropped:
                tables.discard(dropped)
            else:
                tables.discard(renamed_from)
                tables.add(renamed_to)
    return tables


def _create_private(path: Path) -> None:
    """Create/truncate ``path`` at 0600 before any data lands in it."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, 0o600)
    finally:
        os.close(descriptor)


def backup_database(store: Store, *, out_path: str, force: bool = False) -> dict[str, Any]:
    destination = Path(out_path)
    if destination.exists() and not force:
        raise ValidationError(f"{out_path} already exists; pass --force to overwrite")
    try:
        if destination.parent != Path(""):
            destination.parent.mkdir(parents=True, exist_ok=True)
        _create_private(destination)
        target = sqlite3.connect(destination)
        try:
            store.connection.backup(target)
        finally:
            target.close()
    except (OSError, sqlite3.Error) as exc:
        raise StorageError(f"backup to {out_path} failed: {exc}") from exc
    return {
        "path": out_path,
        "schema_version": store.schema_version,
        "bytes": destination.stat().st_size,
    }


def _validate_backup(path: Path) -> int:
    if not path.exists():
        raise ValidationError(f"backup {path} does not exist")
    try:
        connection = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True)
        try:
            integrity = [str(row[0]) for row in connection.execute("PRAGMA integrity_check")]
            if integrity != ["ok"]:
                raise ValidationError(f"backup {path} fails its integrity check: {integrity}")
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            tables = {
                str(row[0])
                for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
        finally:
            connection.close()
    except sqlite3.Error as exc:
        raise ValidationError(f"backup {path} is not a readable database: {exc}") from exc
    if version > MIGRATIONS[-1][0]:
        raise ValidationError(
            f"backup schema {version} is newer than this build supports ({MIGRATIONS[-1][0]})"
        )
    missing = _expected_tables(version) - tables
    if missing:
        raise ValidationError(f"backup {path} is missing tables: {', '.join(sorted(missing))}")
    return version


def restore_database(
    *, database_path: str, backup_path: str, force: bool = False
) -> dict[str, Any]:
    """Replace the database file with a validated backup.

    The caller must have closed any open ``Store`` on the database.
    Without ``force`` an existing database is never overwritten.
    """
    destination = Path(database_path)
    source = Path(backup_path)
    version = _validate_backup(source)
    if destination.exists() and not force:
        raise ValidationError(
            f"{database_path} already exists; pass --force to replace it with the backup"
        )
    temporary = destination.with_suffix(destination.suffix + ".restore-tmp")
    try:
        source_connection = sqlite3.connect(f"file:{quote(str(source))}?mode=ro", uri=True)
        try:
            _create_private(temporary)
            target = sqlite3.connect(temporary)
            try:
                source_connection.backup(target)
            finally:
                target.close()
        finally:
            source_connection.close()
        os.replace(temporary, destination)
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = Path(str(destination) + suffix)
            if sidecar.exists():
                sidecar.unlink()
    except (OSError, sqlite3.Error) as exc:
        raise StorageError(f"restore from {backup_path} failed: {exc}") from exc
    return {"database": database_path, "restored_from": backup_path, "schema_version": version}
