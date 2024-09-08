"""Goods receipt, the reorder report and draft generation.

Receiving is the only way a purchase order becomes stock: one line
at a time, into a named lot with a future expiry, through the same
``apply_movement`` ledger path as a manual receipt, so batches,
movements and the controlled register cannot disagree. Receiving
more than a line's outstanding quantity refuses the whole receipt
and writes nothing. The order status is derived after each receipt:
``partially_received`` until every line is full, then ``received``.

The reorder report is per branch. A medicine appears when its usable
(unexpired) on-hand at the branch is at or below its reorder level
(and a reorder level is set). The suggested quantity tops stock back
up to twice the reorder level, net of what open orders - draft
through partially received - already have on the way:

    suggested = max(0, 2 * reorder_level - on_hand - on_order)

Generating a draft for a supplier takes that supplier's preferred
medicines with a positive suggestion at one branch; because the new
draft itself counts as on-order, generating twice does not duplicate
the order.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import audit_status, fetch_dicts, now_iso
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.inventory import get_medicine, require_witness
from vetora.procurement import (
    add_purchase_order_line,
    create_purchase_order,
    fetch_order,
    get_purchase_order,
    order_lines,
)
from vetora.procurement_suppliers import get_supplier, require_active_supplier
from vetora.stock import apply_movement
from vetora.store import Store
from vetora.validation import (
    parse_date,
    require_actor,
    require_bounded_int,
    require_text,
    utc_today,
)


def _receipt_batch(
    store: Store, *, medicine_id: int, branch_id: int, lot: str, expires_on: str
) -> int:
    """The batch a receipt lands in: same lot reuses, expiry must agree."""
    row = store.connection.execute(
        "SELECT id, expires_on FROM medicine_batches"
        " WHERE medicine_id = ? AND branch_id = ? AND lot = ?",
        (medicine_id, branch_id, lot),
    ).fetchone()
    if row is None:
        cursor = store.connection.execute(
            "INSERT INTO medicine_batches (medicine_id, branch_id, lot, expires_on, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (medicine_id, branch_id, lot, expires_on, now_iso()),
        )
        return int(cursor.lastrowid or 0)
    if str(row["expires_on"]) != expires_on:
        raise ValidationError(f"lot {lot} already exists with expiry {row['expires_on']}")
    return int(row["id"])


def receive_purchase_order(
    store: Store,
    *,
    actor: str,
    order_id: int,
    sku: str,
    lot: str,
    expires_on: str,
    quantity: int,
    witness: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    qty = require_bounded_int(quantity, field="quantity", minimum=1, maximum=1_000_000)
    clean_lot = require_text(lot, field="lot", max_length=64)
    expiry = parse_date(expires_on, field="expires on")
    if expiry <= utc_today():
        raise ValidationError("cannot receive stock that is expired or expires today")
    with store.transaction():
        order = fetch_order(store, order_id)
        if order["status"] not in ("approved", "partially_received"):
            raise InvalidStateError(
                f"purchase order {order_id} is {order['status']};"
                " only an approved order can be received against"
            )
        site = resolve_branch(store, int(order["branch_id"]), require_active=True)
        medicine = get_medicine(store, sku)
        clean_witness = require_witness(medicine, actor, witness)
        line = next(
            (
                item
                for item in order_lines(store, order_id)
                if item["medicine_id"] == medicine["id"]
            ),
            None,
        )
        if line is None:
            raise NotFoundError(f"purchase order {order_id} has no line for {medicine['sku']}")
        outstanding = int(line["quantity_outstanding"])
        if qty > outstanding:
            raise InvalidStateError(
                f"receiving {qty} of {medicine['sku']} would over-receive purchase order"
                f" {order_id}; only {outstanding} outstanding"
            )
        batch_id = _receipt_batch(
            store,
            medicine_id=int(medicine["id"]),
            branch_id=int(site["id"]),
            lot=clean_lot,
            expires_on=expiry.isoformat(),
        )
        movement = apply_movement(
            store,
            batch_id=batch_id,
            kind="receive",
            delta=qty,
            reason=f"purchase order {order_id} receipt",
            actor=actor,
            witness=clean_witness,
        )
        store.connection.execute(
            "UPDATE purchase_order_lines SET quantity_received = quantity_received + ?"
            " WHERE id = ?",
            (qty, line["id"]),
        )
        remaining = store.connection.execute(
            "SELECT COALESCE(SUM(quantity_ordered - quantity_received), 0)"
            " FROM purchase_order_lines WHERE order_id = ?",
            (order_id,),
        ).fetchone()[0]
        new_status = "received" if int(remaining) == 0 else "partially_received"
        store.connection.execute(
            "UPDATE purchase_orders SET status = ? WHERE id = ?", (new_status, order_id)
        )
        store.audit(
            actor,
            "receive",
            "purchase_order",
            order_id,
            f"{medicine['sku']} {clean_lot} x{qty} at {site['code']}",
            now_iso(),
        )
        store.audit(
            actor,
            "receive",
            "medicine",
            int(medicine["id"]),
            f"{site['code']} {clean_lot} via purchase order {order_id}",
            now_iso(),
        )
        if new_status != order["status"]:
            audit_status(
                store,
                actor=actor,
                entity="purchase_order",
                entity_id=order_id,
                current=str(order["status"]),
                new_status=new_status,
            )
    result = get_purchase_order(store, order_id)
    result["receipt"] = {
        **movement,
        "sku": medicine["sku"],
        "lot": clean_lot,
        "expires_on": expiry.isoformat(),
        "quantity": qty,
        "branch_code": site["code"],
    }
    return result


def reorder_report(
    store: Store, *, branch: str | int | None = None, supplier: str | None = None
) -> list[dict[str, Any]]:
    """Medicines at or below reorder level, suggested quantity netted."""
    supplier_id = get_supplier(store, supplier)["id"] if supplier is not None else None
    branch_id = branch_filter_id(store, branch)
    rows = fetch_dicts(
        store,
        "SELECT br.code AS branch_code, m.sku, m.name, m.unit, m.reorder_level,"
        " s.code AS preferred_supplier_code, s.lead_time_days,"
        " COALESCE((SELECT SUM(quantity_on_hand) FROM medicine_batches b"
        "           WHERE b.medicine_id = m.id AND b.branch_id = br.id"
        "           AND b.expires_on >= date('now')), 0) AS quantity_on_hand,"
        " COALESCE((SELECT SUM(l.quantity_ordered - l.quantity_received)"
        "           FROM purchase_order_lines l"
        "           JOIN purchase_orders po ON po.id = l.order_id"
        "           WHERE l.medicine_id = m.id AND po.branch_id = br.id"
        "           AND po.status IN ('draft', 'submitted', 'approved',"
        "                             'partially_received')), 0) AS on_order_quantity"
        " FROM medicines m CROSS JOIN branches br"
        " LEFT JOIN suppliers s ON s.id = m.preferred_supplier_id"
        " WHERE m.reorder_level > 0 AND br.status = 'active'"
        " AND (? IS NULL OR br.id = ?) AND (? IS NULL OR m.preferred_supplier_id = ?)"
        " ORDER BY br.code, m.sku",
        (branch_id, branch_id, supplier_id, supplier_id),
    )
    return [
        {
            **row,
            "suggested_quantity": max(
                0,
                2 * int(row["reorder_level"])
                - int(row["quantity_on_hand"])
                - int(row["on_order_quantity"]),
            ),
        }
        for row in rows
        if int(row["quantity_on_hand"]) <= int(row["reorder_level"])
    ]


def generate_purchase_order(
    store: Store,
    *,
    actor: str,
    supplier: str,
    unit_cost: str,
    branch: str | int | None = None,
    expected_on: str | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    """Draft an order for a supplier's preferred medicines below reorder.

    ``unit_cost`` is the estimated cost applied to every generated
    line; lines stay editable while the order is a draft.
    """
    actor = require_actor(actor)
    with store.transaction():
        chosen = require_active_supplier(store, supplier)
        site = resolve_branch(store, branch, require_active=True)
        wanted = [
            row
            for row in reorder_report(store, branch=str(site["code"]), supplier=supplier)
            if int(row["suggested_quantity"]) > 0
        ]
        if not wanted:
            raise InvalidStateError(
                f"nothing to reorder from {chosen['code']} at branch {site['code']};"
                " preferred medicines are above reorder level or already on order"
            )
        expected = (
            expected_on or (utc_today() + timedelta(days=int(chosen["lead_time_days"]))).isoformat()
        )
        order = create_purchase_order(
            store,
            actor=actor,
            supplier=supplier,
            branch=str(site["code"]),
            expected_on=expected,
            notes=notes or "generated from reorder report",
        )
        for row in wanted:
            order = add_purchase_order_line(
                store,
                actor=actor,
                order_id=int(order["id"]),
                sku=str(row["sku"]),
                quantity=int(row["suggested_quantity"]),
                unit_cost=unit_cost,
            )
        store.audit(
            actor,
            "generate",
            "purchase_order",
            int(order["id"]),
            f"{len(wanted)} line(s) from reorder report",
            now_iso(),
        )
    return order
