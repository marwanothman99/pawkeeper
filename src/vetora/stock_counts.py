"""Physical stock counts and reconciliation against the movement ledger.

A count belongs to one branch and snapshots only that branch's
batches, so two sites can count at the same time and a lot name is
resolved within the count's branch.

Starting a count snapshots every batch's expected quantity. Recording
counts never changes stock; completing the count applies one ``adjust``
movement per variance, in one transaction, so the ledger explains every
correction. An incomplete count cannot complete - uncounted batches
are reported, never assumed correct.
"""

from __future__ import annotations

import json

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import audit_now, fetch_limited, fetch_result, fetch_results, insert_row, now_iso
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.inventory import get_medicine, require_witness
from vetora.results_inventory import (
    StockCount,
    StockCountCompletion,
    StockCountLine,
    StockMovement,
    count_from_row,
    count_line_from_row,
)
from vetora.stock import apply_movement
from vetora.store import Store
from vetora.validation import (
    parse_date,
    require_actor,
    require_choice,
    require_positive_id,
    require_text,
)

COUNT_STATUSES = ("open", "completed", "cancelled")


def start_stock_count(
    store: Store, *, actor: str, counted_on: str, branch: str | int | None = None
) -> StockCount:
    actor = require_actor(actor)
    day = parse_date(counted_on, field="counted on")
    with store.transaction():
        site = resolve_branch(store, branch, require_active=True)
        open_count = store.connection.execute(
            "SELECT id FROM stock_counts WHERE status = 'open' AND branch_id = ?"
            " ORDER BY id LIMIT 1",
            (site["id"],),
        ).fetchone()
        if open_count is not None:
            raise InvalidStateError(
                f"stock count {open_count[0]} is still open at branch {site['code']};"
                " complete or cancel it first"
            )
        count_id = insert_row(
            store,
            "INSERT INTO stock_counts (branch_id, counted_on, status, created_by, created_at)"
            " VALUES (?, ?, 'open', ?, ?)",
            (site["id"], day.isoformat(), actor, now_iso()),
        )
        store.connection.execute(
            "INSERT INTO stock_count_lines (count_id, batch_id, expected_quantity)"
            " SELECT ?, id, quantity_on_hand FROM medicine_batches WHERE branch_id = ?",
            (count_id, site["id"]),
        )
        audit_now(
            store, actor, "start", "stock_count", count_id, f"{site['code']} {day.isoformat()}"
        )
    return get_stock_count(store, count_id)


_COUNT_SELECT = (
    "SELECT c.id, c.branch_id, br.code AS branch_code, c.counted_on, c.status,"
    " c.created_by, c.completed_by,"
    " c.created_at, c.completed_at, COUNT(l.id) AS lines,"
    " COALESCE(SUM(CASE WHEN l.counted_quantity IS NOT NULL THEN 1 ELSE 0 END), 0)"
    "   AS counted_lines,"
    " COALESCE(SUM(CASE WHEN l.counted_quantity IS NOT NULL"
    "          AND l.counted_quantity != l.expected_quantity THEN 1 ELSE 0 END), 0)"
    "   AS variance_lines,"
    " COALESCE(SUM(l.counted_quantity - l.expected_quantity), 0) AS net_variance"
    " FROM stock_counts c JOIN branches br ON br.id = c.branch_id"
    " LEFT JOIN stock_count_lines l ON l.count_id = c.id"
)


def get_stock_count(store: Store, count_id: int) -> StockCount:
    require_positive_id(count_id, field="stock count id")
    return fetch_result(
        store,
        _COUNT_SELECT + " WHERE c.id = ? GROUP BY c.id",
        (count_id,),
        missing=f"stock count {count_id} does not exist",
        convert=count_from_row,
    )


def list_stock_counts(
    store: Store,
    *,
    status: str | None = None,
    limit: int = 50,
    branch: str | int | None = None,
) -> list[StockCount]:
    require_choice(status, COUNT_STATUSES, field="status", include_value=False)
    branch_id = branch_filter_id(store, branch)
    return fetch_limited(
        store,
        _COUNT_SELECT + " WHERE (? IS NULL OR c.status = ?)"
        " AND (? IS NULL OR c.branch_id = ?)"
        " GROUP BY c.id ORDER BY c.id DESC",
        (status, status, branch_id, branch_id),
        count_from_row,
        limit,
    )


def stock_count_lines(store: Store, *, count_id: int) -> list[StockCountLine]:
    get_stock_count(store, count_id)
    return fetch_results(
        store,
        "SELECT l.id, l.count_id, l.batch_id, m.sku, m.name, m.controlled,"
        " br.code AS branch_code, b.lot,"
        " b.expires_on, l.expected_quantity, l.counted_quantity,"
        " CASE WHEN l.counted_quantity IS NULL THEN NULL"
        "      ELSE l.counted_quantity - l.expected_quantity END AS variance"
        " FROM stock_count_lines l"
        " JOIN medicine_batches b ON b.id = l.batch_id"
        " JOIN medicines m ON m.id = b.medicine_id"
        " JOIN branches br ON br.id = b.branch_id"
        " WHERE l.count_id = ? ORDER BY m.sku, b.expires_on, b.id",
        (count_id,),
        convert=count_line_from_row,
    )


def _require_open(store: Store, count_id: int) -> StockCount:
    count = get_stock_count(store, count_id)
    if count["status"] != "open":
        raise InvalidStateError(f"stock count {count_id} is {count['status']} and final")
    return count


def record_counted_quantity(
    store: Store, *, actor: str, count_id: int, sku: str, lot: str, quantity: int
) -> StockCount:
    actor = require_actor(actor)
    if quantity < 0:
        raise ValidationError("counted quantity must not be negative")
    clean_lot = require_text(lot, field="lot", max_length=64)
    with store.transaction():
        count = _require_open(store, count_id)
        medicine = get_medicine(store, sku)
        cursor = store.connection.execute(
            "UPDATE stock_count_lines SET counted_quantity = ?"
            " WHERE count_id = ? AND batch_id = ("
            "   SELECT id FROM medicine_batches"
            "   WHERE medicine_id = ? AND branch_id = ? AND lot = ?)",
            (quantity, count_id, medicine["id"], count["branch_id"], clean_lot),
        )
        if cursor.rowcount == 0:
            raise NotFoundError(
                f"lot {clean_lot} of {medicine['sku']} at branch {count['branch_code']}"
                f" is not part of count {count_id}"
            )
        audit_now(
            store,
            actor,
            "record",
            "stock_count",
            count_id,
            f"{medicine['sku']} {clean_lot}: {quantity}",
        )
    return get_stock_count(store, count_id)


def complete_stock_count(
    store: Store, *, actor: str, count_id: int, witness: str | None = None
) -> StockCountCompletion:
    """Apply every variance as an adjust movement, all or nothing."""
    actor = require_actor(actor)
    with store.transaction():
        _require_open(store, count_id)
        lines = stock_count_lines(store, count_id=count_id)
        uncounted = [line for line in lines if line["counted_quantity"] is None]
        if uncounted:
            names = ", ".join(f"{line['sku']} {line['lot']}" for line in uncounted[:5])
            raise InvalidStateError(f"{len(uncounted)} batch(es) not counted yet: {names}")
        # One batched read of current quantities: stock may have moved
        # since the snapshot, so reconcile against the counted quantity,
        # not the stale expected quantity - without a query per line.
        current = {
            int(row["id"]): int(row["quantity_on_hand"])
            for row in store.connection.execute(
                "SELECT id, quantity_on_hand FROM medicine_batches"
                " WHERE id IN (SELECT value FROM json_each(?))",
                (json.dumps([line["batch_id"] for line in lines]),),
            ).fetchall()
        }
        adjustments: list[StockMovement] = []
        for line in lines:
            if line["variance"] == 0:
                continue
            clean_witness = require_witness(line, actor, witness)
            # counted = expected + variance; uncounted lines (variance
            # null) were refused above, so variance is an int here.
            variance = line["variance"]
            delta = line["expected_quantity"] + (variance or 0) - current[line["batch_id"]]
            if delta == 0:
                continue
            adjustments.append(
                apply_movement(
                    store,
                    batch_id=line["batch_id"],
                    kind="adjust",
                    delta=delta,
                    reason=f"stock count {count_id} reconciliation",
                    actor=actor,
                    witness=clean_witness,
                )
            )
        store.connection.execute(
            "UPDATE stock_counts SET status = 'completed', completed_by = ?,"
            " completed_at = ? WHERE id = ?",
            (actor, now_iso(), count_id),
        )
        audit_now(
            store, actor, "complete", "stock_count", count_id, f"{len(adjustments)} adjustment(s)"
        )
    return {"count": get_stock_count(store, count_id), "adjustments": adjustments}


def cancel_stock_count(store: Store, *, actor: str, count_id: int) -> StockCount:
    actor = require_actor(actor)
    with store.transaction():
        _require_open(store, count_id)
        store.connection.execute(
            "UPDATE stock_counts SET status = 'cancelled' WHERE id = ?", (count_id,)
        )
        audit_now(store, actor, "cancel", "stock_count", count_id, "")
    return get_stock_count(store, count_id)
