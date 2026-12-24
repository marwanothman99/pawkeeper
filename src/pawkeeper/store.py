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

from pawkeeper.errors import StorageError
from pawkeeper.migrations import MIGRATIONS

__all__ = ["MIGRATIONS", "Store"]


def _statements(script: str) -> list[str]:
    """Split a migration script without breaking on ';' inside literals.

    ``sqlite3.complete_statement`` knows SQL quoting, so a semicolon in a
    string default or trigger body stays inside its statement; each
    statement then executes inside the migration's one transaction.
    """
    statements: list[str] = []
    buffer = ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            if buffer.strip(" \t\r\n;"):
                statements.append(buffer)
            buffer = ""
    if buffer.strip():
        statements.append(buffer)
    return statements


class Store:
    """Owns one SQLite connection and its migration/transaction rules."""

    def __init__(self, path: Path, *, busy_timeout_ms: int = 5000) -> None:
        self.path = path
        self._depth = 0
        if str(path) != ":memory:" and path.exists() and not path.is_file():
            # chmod/connect on a directory or device would mangle
            # something that was never a database; refuse it typed.
            raise StorageError(f"database path {path} is not a regular file")
        try:
            if path.parent != Path(""):
                path.parent.mkdir(parents=True, exist_ok=True)
            self.connection = sqlite3.connect(path, isolation_level=None)
            if str(path) != ":memory:":
                # Tighten even a pre-existing file: the database holds
                # client contact details and medical notes.
                os.chmod(path, 0o600)
        except (OSError, sqlite3.Error) as exc:
            raise StorageError(f"cannot open database at {path}: {exc}") from exc
        self.connection.row_factory = sqlite3.Row
        # A second writer waits this long for BEGIN IMMEDIATE before the
        # lock failure surfaces as a typed StorageError, not a traceback.
        self.connection.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.execute("PRAGMA journal_mode = WAL")
        self._migrate()
        if str(path) != ":memory:":
            # SQLite mirrors the database mode onto sidecars it creates,
            # but a -wal/-shm left by a crashed process keeps whatever
            # mode it had; tighten all three so client data cannot leak
            # through a sidecar under a permissive umask.
            for suffix in ("", "-wal", "-shm"):
                sidecar = Path(f"{path}{suffix}")
                if sidecar.exists():
                    os.chmod(sidecar, 0o600)

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @property
    def in_transaction(self) -> bool:
        """True while a ``transaction()`` block is open on this store."""
        return self._depth > 0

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
            # A table rebuild (rename aside, create, copy, drop) needs
            # foreign keys off and legacy rename semantics so references
            # in other tables keep naming the replacement table, not the
            # renamed original. Both pragmas are no-ops inside a
            # transaction, so they wrap it; integrity is then proven by
            # foreign_key_check before the commit, per SQLite's own
            # procedure for schema rebuilds.
            self.connection.execute("PRAGMA foreign_keys = OFF")
            self.connection.execute("PRAGMA legacy_alter_table = ON")
            try:
                self.connection.execute("BEGIN IMMEDIATE")
                for statement in _statements(script):
                    self.connection.execute(statement)
                violations = self.connection.execute("PRAGMA foreign_key_check").fetchall()
                if violations:
                    raise sqlite3.IntegrityError(
                        f"{len(violations)} foreign key violation(s) after rebuild"
                    )
                self.connection.execute(f"PRAGMA user_version = {version}")
                self.connection.execute("COMMIT")
            except sqlite3.Error as exc:
                self.connection.execute("ROLLBACK")
                raise StorageError(f"migration {version} failed: {exc}") from exc
            finally:
                self.connection.execute("PRAGMA legacy_alter_table = OFF")
                self.connection.execute("PRAGMA foreign_keys = ON")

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
        try:
            self.connection.execute("BEGIN IMMEDIATE")
        except sqlite3.Error as exc:
            raise StorageError(f"database is busy or locked: {exc}") from exc
        self._depth = 1
        try:
            yield self.connection
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise
        else:
            try:
                self.connection.execute("COMMIT")
            except sqlite3.Error as exc:
                self.connection.execute("ROLLBACK")
                raise StorageError(f"commit failed: {exc}") from exc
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
