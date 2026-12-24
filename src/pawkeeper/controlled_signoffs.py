"""Periodic controlled-drug reconciliation sign-offs and the period guard.

A sign-off records counted versus book quantity for one branch and
medicine over a period, signed by two distinct people; a non-zero
variance opens an investigation in the same transaction. Once signed,
controlled movements dated on or before the period end are refused
at the ``apply_movement`` choke point, so a closed period cannot
quietly change underneath the signature.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from pawkeeper.branches import branch_filter_id, resolve_branch
from pawkeeper.common import (
    audit_now,
    fetch_filtered,
    fetch_result,
    insert_or_conflict,
    now_iso,
)
from pawkeeper.controlled_audit import require_controlled_medicine
from pawkeeper.controlled_cases import add_note_row, insert_investigation
from pawkeeper.errors import InvalidStateError, ValidationError
from pawkeeper.money import parse_cents, require_non_negative
from pawkeeper.results_inventory import (
    ControlledSignoff,
    ControlledSignoffResult,
    signoff_from_row,
)
from pawkeeper.store import Store
from pawkeeper.validation import format_instant, parse_date, require_actor

SIGNOFF_SELECT = (
    "SELECT s.id, s.branch_id, br.code AS branch_code, s.medicine_id, m.sku,"
    " m.name, m.unit, s.period_start, s.period_end, s.counted_quantity,"
    " s.book_quantity, s.variance_units, s.unit_cents AS unit_price_cents, s.variance_cents,"
    " s.counted_by, s.signed_by, s.created_at FROM controlled_signoffs s"
    " JOIN branches br ON br.id = s.branch_id"
    " JOIN medicines m ON m.id = s.medicine_id"
)


def signoff_reconciliation(
    store: Store,
    *,
    actor: str,
    sku: str,
    counted_quantity: int,
    counted_by: str,
    unit_price: str,
    period_start: str,
    period_end: str,
    branch: str | int | None = None,
) -> ControlledSignoffResult:
    """Two-person periodic sign-off: counted quantity against the book.

    The book quantity is recomputed from the movement ledger up to
    the period end in SQL. ``actor`` signs; ``counted_by`` counted;
    they must differ. A non-zero variance opens an investigation in
    the same transaction so it cannot be signed away silently.
    """
    actor = require_actor(actor)
    counter = require_actor(counted_by)
    if counter == actor:
        raise ValidationError("the counter and the signer must be different people")
    if counted_quantity < 0:
        raise ValidationError("counted quantity must not be negative")
    start = parse_date(period_start, field="period start")
    end = parse_date(period_end, field="period end")
    if end < start:
        raise ValidationError("period end must not be before period start")
    if end > datetime.now(timezone.utc).date():
        raise ValidationError("cannot sign off a period that has not ended yet")
    unit_cents = require_non_negative(
        parse_cents(unit_price, field="unit price"), field="unit price"
    )
    end_exclusive = format_instant(
        datetime(end.year, end.month, end.day, tzinfo=timezone.utc) + timedelta(days=1)
    )
    with store.transaction():
        site = resolve_branch(store, branch, require_active=True)
        medicine = require_controlled_medicine(store, sku)
        book = int(
            store.connection.execute(
                "SELECT COALESCE(SUM(s.quantity_delta), 0) FROM stock_movements s"
                " JOIN medicine_batches b ON b.id = s.batch_id"
                " WHERE b.medicine_id = ? AND b.branch_id = ? AND s.created_at < ?",
                (medicine["id"], site["id"], end_exclusive),
            ).fetchone()[0]
        )
        variance = counted_quantity - book
        signoff_id = insert_or_conflict(
            store,
            "INSERT INTO controlled_signoffs (branch_id, medicine_id, period_start,"
            " period_end, counted_quantity, book_quantity, variance_units,"
            " unit_cents, variance_cents, counted_by, signed_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                site["id"],
                medicine["id"],
                start.isoformat(),
                end.isoformat(),
                counted_quantity,
                book,
                variance,
                unit_cents,
                variance * unit_cents,
                counter,
                actor,
                now_iso(),
            ),
            conflict=f"{medicine['sku']} at branch {site['code']} is already"
            f" signed off for {start.isoformat()} to {end.isoformat()}",
        )
        investigation_id = None
        if variance != 0:
            investigation_id = insert_investigation(
                store,
                branch_id=int(site["id"]),
                medicine_id=int(medicine["id"]),
                source="signoff",
                variance_units=variance,
                opened_by=actor,
                signoff_id=signoff_id,
            )
            add_note_row(
                store,
                investigation_id,
                actor,
                f"Opened by sign-off {signoff_id}: counted {counted_quantity}"
                f" against book {book}",
            )
        audit_now(
            store,
            actor,
            "signoff",
            "controlled_signoff",
            signoff_id,
            f"{site['code']} {medicine['sku']} {variance:+d}",
        )
    return {**_signoff_row(store, signoff_id), "investigation_id": investigation_id}


def _signoff_row(store: Store, signoff_id: int) -> ControlledSignoff:
    return fetch_result(
        store,
        SIGNOFF_SELECT + " WHERE s.id = ?",
        (signoff_id,),
        missing=f"controlled signoff {signoff_id} does not exist",
        convert=signoff_from_row,
    )


def list_signoffs(
    store: Store, *, branch: str | int | None = None, sku: str | None = None, limit: int = 100
) -> list[ControlledSignoff]:
    branch_id = branch_filter_id(store, branch)
    clean_sku = str(require_controlled_medicine(store, sku)["sku"]) if sku else None
    return fetch_filtered(
        store,
        SIGNOFF_SELECT,
        {"branch_id": ("s.branch_id = :branch_id", branch_id), "sku": ("m.sku = :sku", clean_sku)},
        order="s.period_end DESC, s.id DESC",
        convert=signoff_from_row,
        limit=limit,
    )


def require_period_open(store: Store, batch_id: int) -> None:
    """Refuse a controlled movement dated inside a signed-off period.

    Movements are stamped when they happen, so the guard compares
    today (UTC) with the latest signed period end for the batch's
    branch and medicine: on or before that date the register is
    closed. This is the single choke point - receiving, dispensing,
    waste, transfers, stock-count adjustments and surgery
    administrations all pass through ``apply_movement``.
    """
    today = datetime.now(timezone.utc).date().isoformat()
    row = store.connection.execute(
        "SELECT m.sku, br.code AS branch_code, MAX(s.period_end) AS period_end"
        " FROM medicine_batches b JOIN medicines m ON m.id = b.medicine_id"
        " JOIN branches br ON br.id = b.branch_id"
        " JOIN controlled_signoffs s ON s.medicine_id = b.medicine_id"
        "   AND s.branch_id = b.branch_id AND s.period_end >= ?"
        " WHERE b.id = ? AND m.controlled = 1 GROUP BY m.sku, br.code",
        (today, batch_id),
    ).fetchone()
    if row is not None:
        raise InvalidStateError(
            f"{row['sku']} at branch {row['branch_code']} is signed off"
            f" through {row['period_end']}; controlled movements in a"
            " closed period are refused"
        )
