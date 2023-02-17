"""SQLite persistence: append-only migrations and one transaction boundary.

The database file is created ``0600`` because it holds client contact
details and medical notes. Multi-row writes run inside ``BEGIN IMMEDIATE``
so check-then-write rules re-read state under the write lock; nested calls
join the outer transaction instead of committing early.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from vetora.errors import StorageError

# Migrations are append-only: never edit a shipped entry, add the next one.
MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        1,
        """
        CREATE TABLE owners (
            id INTEGER PRIMARY KEY,
            full_name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            phone TEXT,
            address TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE animals (
            id INTEGER PRIMARY KEY,
            owner_id INTEGER NOT NULL REFERENCES owners(id),
            name TEXT NOT NULL,
            species TEXT NOT NULL,
            breed TEXT,
            sex TEXT NOT NULL CHECK (sex IN ('female', 'male', 'unknown')),
            neutered INTEGER NOT NULL DEFAULT 0 CHECK (neutered IN (0, 1)),
            birth_date TEXT,
            microchip TEXT UNIQUE,
            weight_grams INTEGER CHECK (weight_grams IS NULL OR weight_grams > 0),
            created_at TEXT NOT NULL
        );
        CREATE INDEX animals_owner_idx ON animals(owner_id);
        CREATE TABLE staff (
            id INTEGER PRIMARY KEY,
            full_name TEXT NOT NULL,
            role TEXT NOT NULL CHECK (role IN ('veterinarian', 'nurse', 'receptionist')),
            email TEXT NOT NULL UNIQUE,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_at TEXT NOT NULL
        );
        CREATE TABLE rooms (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL CHECK (kind IN ('consult', 'surgery', 'imaging', 'isolation')),
            created_at TEXT NOT NULL
        );
        CREATE TABLE appointments (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            veterinarian_id INTEGER NOT NULL REFERENCES staff(id),
            room_id INTEGER NOT NULL REFERENCES rooms(id),
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL,
            reason TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'booked'
                CHECK (status IN ('booked', 'checked_in', 'completed', 'cancelled', 'no_show')),
            created_at TEXT NOT NULL,
            CHECK (ends_at > starts_at)
        );
        CREATE INDEX appointments_vet_time_idx
            ON appointments(veterinarian_id, starts_at, ends_at);
        CREATE INDEX appointments_room_time_idx
            ON appointments(room_id, starts_at, ends_at);
        CREATE INDEX appointments_animal_time_idx
            ON appointments(animal_id, starts_at, ends_at);
        CREATE TABLE audit_log (
            id INTEGER PRIMARY KEY,
            actor TEXT NOT NULL,
            action TEXT NOT NULL,
            entity TEXT NOT NULL,
            entity_id INTEGER NOT NULL,
            detail TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX audit_entity_idx ON audit_log(entity, entity_id);
        """,
    ),
)


class Store:
    """Owns one SQLite connection and its migration/transaction rules."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._depth = 0
        try:
            if path.parent != Path(""):
                path.parent.mkdir(parents=True, exist_ok=True)
            existed = path.exists()
            self.connection = sqlite3.connect(path, isolation_level=None)
            if not existed and str(path) != ":memory:":
                os.chmod(path, 0o600)
        except (OSError, sqlite3.Error) as exc:
            raise StorageError(f"cannot open database at {path}: {exc}") from exc
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.execute("PRAGMA journal_mode = WAL")
        self._migrate()

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @property
    def schema_version(self) -> int:
        row = self.connection.execute("PRAGMA user_version").fetchone()
        return int(row[0])

    def _migrate(self) -> None:
        expected = [version for version, _ in MIGRATIONS]
        if expected != list(range(1, len(expected) + 1)):
            raise StorageError("migration versions are not contiguous from 1")
        current = self.schema_version
        if current > len(MIGRATIONS):
            raise StorageError(
                f"database schema {current} is newer than this build supports "
                f"({len(MIGRATIONS)}); refusing to open it"
            )
        for version, script in MIGRATIONS:
            if version <= current:
                continue
            try:
                self.connection.execute("BEGIN IMMEDIATE")
                for statement in script.split(";"):
                    if statement.strip():
                        self.connection.execute(statement)
                self.connection.execute(f"PRAGMA user_version = {version}")
                self.connection.execute("COMMIT")
            except sqlite3.Error as exc:
                self.connection.execute("ROLLBACK")
                raise StorageError(f"migration {version} failed: {exc}") from exc

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Join the outer transaction when nested; commit only at depth zero."""
        if self._depth > 0:
            self._depth += 1
            try:
                yield self.connection
            finally:
                self._depth -= 1
            return
        self.connection.execute("BEGIN IMMEDIATE")
        self._depth = 1
        try:
            yield self.connection
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise
        else:
            self.connection.execute("COMMIT")
        finally:
            self._depth = 0

    def audit(
        self,
        actor: str,
        action: str,
        entity: str,
        entity_id: int,
        detail: str,
        created_at: str,
    ) -> None:
        self.connection.execute(
            "INSERT INTO audit_log (actor, action, entity, entity_id, detail, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (actor, action, entity, entity_id, detail, created_at),
        )
