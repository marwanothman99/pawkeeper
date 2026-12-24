"""Stock ledger queries: batches, expiry, register and history.

Read-only views over the batches and movement rows that
``pawkeeper.stock`` writes, split out so the movement rules and the
reporting queries each stay one readable module. Every row carries
its branch code, because a lot name alone no longer identifies a
batch across a network.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from pawkeeper.branches import branch_filter_id
from pawkeeper.common import fetch_limited, fetch_results
from pawkeeper.errors import ValidationError
from pawkeeper.inventory import get_medicine
from pawkeeper.results_inventory import (
    ControlledRegisterEntry,
    ExpiringBatch,
    MedicineBatch,
    MovementHistoryEntry,
    batch_from_row,
    expiring_from_row,
    history_from_row,
    register_from_row,
)
from pawkeeper.store import Store
from pawkeeper.validation import parse_date, require_text


def list_batches(store: Store, *, sku: str, branch: str | int | None = None) -> list[MedicineBatch]:
    medicine = get_medicine(store, sku)
    branch_id = branch_filter_id(store, branch)
    return fetch_results(
        store,
        "SELECT b.id, b.medicine_id, b.branch_id, br.code AS branch_code, b.lot,"
        " b.expires_on, b.quantity_on_hand, b.created_at FROM medicine_batches b"
        " JOIN branches br ON br.id = b.branch_id"
        " WHERE b.medicine_id = ? AND (? IS NULL OR b.branch_id = ?)"
        " ORDER BY br.code, b.expires_on, b.id",
        (medicine["id"], branch_id, branch_id),
        convert=batch_from_row,
    )


def expiring_batches(
    store: Store,
    *,
    within_days: int,
    on_date: str | None = None,
    branch: str | int | None = None,
) -> list[ExpiringBatch]:
    if within_days < 0:
        raise ValidationError("within days must not be negative")
    today = parse_date(on_date, field="on date") if on_date else datetime.now(timezone.utc).date()
    cutoff: date = today + timedelta(days=within_days)
    branch_id = branch_filter_id(store, branch)
    return fetch_results(
        store,
        "SELECT b.id AS batch_id, m.sku, m.name, br.code AS branch_code, b.lot,"
        " b.expires_on, b.quantity_on_hand FROM medicine_batches b"
        " JOIN medicines m ON m.id = b.medicine_id"
        " JOIN branches br ON br.id = b.branch_id"
        " WHERE b.quantity_on_hand > 0 AND b.expires_on <= ?"
        " AND (? IS NULL OR b.branch_id = ?)"
        " ORDER BY b.expires_on, m.sku, br.code, b.id",
        (cutoff.isoformat(), branch_id, branch_id),
        convert=expiring_from_row,
    )


def controlled_register(
    store: Store, *, sku: str | None = None, limit: int = 200, branch: str | int | None = None
) -> list[ControlledRegisterEntry]:
    """Every movement of controlled medicines, oldest first, with balances."""
    clean_sku = require_text(sku, field="sku", max_length=64).upper() if sku else None
    branch_id = branch_filter_id(store, branch)
    return fetch_limited(
        store,
        "SELECT s.id AS movement_id, m.sku, m.name, br.code AS branch_code, b.lot,"
        " s.kind, s.quantity_delta, s.balance_after, s.reason, s.actor, s.witness,"
        " s.animal_id, s.visit_id, s.surgery_case_id, s.created_at FROM stock_movements s"
        " JOIN medicine_batches b ON b.id = s.batch_id"
        " JOIN medicines m ON m.id = b.medicine_id"
        " JOIN branches br ON br.id = b.branch_id"
        " WHERE m.controlled = 1 AND (? IS NULL OR m.sku = ?)"
        " AND (? IS NULL OR b.branch_id = ?) ORDER BY s.id",
        (clean_sku, clean_sku, branch_id, branch_id),
        register_from_row,
        limit,
    )


def movement_history(store: Store, *, sku: str, limit: int = 200) -> list[MovementHistoryEntry]:
    medicine = get_medicine(store, sku)
    return fetch_limited(
        store,
        "SELECT s.id AS movement_id, br.code AS branch_code, b.lot, s.kind,"
        " s.quantity_delta, s.balance_after, s.reason, s.actor, s.witness,"
        " s.animal_id, s.visit_id, s.surgery_case_id, s.created_at FROM stock_movements s"
        " JOIN medicine_batches b ON b.id = s.batch_id"
        " JOIN branches br ON br.id = b.branch_id"
        " WHERE b.medicine_id = ? ORDER BY s.id DESC",
        (medicine["id"],),
        history_from_row,
        limit,
    )
