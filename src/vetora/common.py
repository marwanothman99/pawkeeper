"""Helpers shared by every domain module, kept in exactly one place."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from vetora.errors import ConflictError
from vetora.store import Store
from vetora.validation import format_instant


def now_iso() -> str:
    return format_instant(datetime.now(timezone.utc))


def row_dict(row: sqlite3.Row) -> dict[str, Any]:
    return dict(row)


def insert_or_conflict(store: Store, sql: str, params: tuple[Any, ...], *, conflict: str) -> int:
    """Insert one row, translating a uniqueness clash into a typed conflict."""
    try:
        cursor = store.connection.execute(sql, params)
    except sqlite3.IntegrityError as exc:
        raise ConflictError(conflict) from exc
    if cursor.lastrowid is None:  # pragma: no cover - sqlite sets it after INSERT
        raise ConflictError(conflict)
    return int(cursor.lastrowid)
