"""Stock ledger queries: batches, expiry, register and history.

Read-only views over the batches and movement rows that
``vetora.stock`` writes, split out so the movement rules and the
reporting queries each stay one readable module. Every row carries
its branch code, because a lot name alone no longer identifies a
batch across a network.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from vetora.branches import resolve_branch
from vetora.common import row_dict
from vetora.errors import ValidationError
from vetora.inventory import get_medicine
from vetora.store import Store
from vetora.validation import parse_date, require_text


def list_batches(
    store: Store, *, sku: str, branch: str | int | None = None
) -> list[dict[str, Any]]:
    medicine = get_medicine(store, sku)
    branch_id = resolve_branch(store, branch)["id"] if branch is not None else None
    rows = store.connection.execute(
        "SELECT b.id, b.medicine_id, b.branch_id, br.code AS branch_code, b.lot,"
        " b.expires_on, b.quantity_on_hand, b.created_at FROM medicine_batches b"
        " JOIN branches br ON br.id = b.branch_id"
        " WHERE b.medicine_id = ? AND (? IS NULL OR b.branch_id = ?)"
        " ORDER BY br.code, b.expires_on, b.id",
        (medicine["id"], branch_id, branch_id),
    ).fetchall()
    return [row_dict(row) for row in rows]


def expiring_batches(
    store: Store,
    *,
    within_days: int,
    on_date: str | None = None,
    branch: str | int | None = None,
) -> list[dict[str, Any]]:
    if within_days < 0:
        raise ValidationError("within days must not be negative")
    today = parse_date(on_date, field="on date") if on_date else datetime.now(timezone.utc).date()
    cutoff: date = today + timedelta(days=within_days)
    branch_id = resolve_branch(store, branch)["id"] if branch is not None else None
    rows = store.connection.execute(
        "SELECT b.id AS batch_id, m.sku, m.name, br.code AS branch_code, b.lot,"
        " b.expires_on, b.quantity_on_hand FROM medicine_batches b"
        " JOIN medicines m ON m.id = b.medicine_id"
        " JOIN branches br ON br.id = b.branch_id"
        " WHERE b.quantity_on_hand > 0 AND b.expires_on <= ?"
        " AND (? IS NULL OR b.branch_id = ?)"
        " ORDER BY b.expires_on, m.sku, br.code, b.id",
        (cutoff.isoformat(), branch_id, branch_id),
    ).fetchall()
    return [row_dict(row) for row in rows]


def controlled_register(
    store: Store, *, sku: str | None = None, limit: int = 200, branch: str | int | None = None
) -> list[dict[str, Any]]:
    """Every movement of controlled medicines, oldest first, with balances."""
    if limit <= 0:
        raise ValidationError("limit must be positive")
    clean_sku = require_text(sku, field="sku", max_length=64).upper() if sku else None
    branch_id = resolve_branch(store, branch)["id"] if branch is not None else None
    rows = store.connection.execute(
        "SELECT s.id AS movement_id, m.sku, m.name, br.code AS branch_code, b.lot,"
        " s.kind, s.quantity_delta, s.balance_after, s.reason, s.actor, s.witness,"
        " s.animal_id, s.visit_id, s.created_at FROM stock_movements s"
        " JOIN medicine_batches b ON b.id = s.batch_id"
        " JOIN medicines m ON m.id = b.medicine_id"
        " JOIN branches br ON br.id = b.branch_id"
        " WHERE m.controlled = 1 AND (? IS NULL OR m.sku = ?)"
        " AND (? IS NULL OR b.branch_id = ?) ORDER BY s.id LIMIT ?",
        (clean_sku, clean_sku, branch_id, branch_id, limit),
    ).fetchall()
    return [row_dict(row) for row in rows]


def movement_history(store: Store, *, sku: str, limit: int = 200) -> list[dict[str, Any]]:
    medicine = get_medicine(store, sku)
    if limit <= 0:
        raise ValidationError("limit must be positive")
    rows = store.connection.execute(
        "SELECT s.id AS movement_id, br.code AS branch_code, b.lot, s.kind,"
        " s.quantity_delta, s.balance_after, s.reason, s.actor, s.witness,"
        " s.animal_id, s.visit_id, s.created_at FROM stock_movements s"
        " JOIN medicine_batches b ON b.id = s.batch_id"
        " JOIN branches br ON br.id = b.branch_id"
        " WHERE b.medicine_id = ? ORDER BY s.id DESC LIMIT ?",
        (medicine["id"], limit),
    ).fetchall()
    return [row_dict(row) for row in rows]
