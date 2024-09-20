"""Purchase orders: ordering stock before it runs out.

An order is drafted for one supplier and one branch, edited only
while draft, submitted with at least one line, and approved by
someone who neither created nor submitted it. Cancelling is
possible until goods arrive; after that the order is a receiving
record (``procurement_receipt``) and can only complete. Totals are SQL-derived cents.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import (
    audit_now,
    audit_status,
    fetch_dict,
    fetch_dicts,
    insert_or_conflict,
    now_iso,
    require_transition,
)
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.inventory import get_medicine
from vetora.money import add_formatted_cents, parse_cents
from vetora.procurement_suppliers import get_supplier, require_active_supplier
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_date,
    require_actor,
    require_bounded_int,
    require_choice,
    require_limit,
    require_positive_id,
    utc_today,
)

PO_STATUSES = ("draft", "submitted", "approved", "partially_received", "received", "cancelled")
_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "draft": ("submitted", "cancelled"),
    "submitted": ("approved", "cancelled"),
    "approved": ("partially_received", "received", "cancelled"),
    "partially_received": ("partially_received", "received"),
    "received": (),
    "cancelled": (),
}
_ORDER_SELECT = (
    "SELECT po.id, po.supplier_id, s.code AS supplier_code, s.name AS supplier_name,"
    " po.branch_id, br.code AS branch_code, po.status, po.created_by, po.submitted_by,"
    " po.submitted_at, po.approved_by, po.approved_at, po.expected_on, po.notes, po.created_at,"
    " COALESCE((SELECT SUM(quantity_ordered * unit_cost_cents) FROM purchase_order_lines"
    "           WHERE order_id = po.id), 0) AS total_cents,"
    " COALESCE((SELECT SUM(quantity_received * unit_cost_cents) FROM purchase_order_lines"
    "           WHERE order_id = po.id), 0) AS received_cents,"
    " COALESCE((SELECT SUM(quantity_ordered) FROM purchase_order_lines"
    "           WHERE order_id = po.id), 0) AS quantity_ordered,"
    " COALESCE((SELECT SUM(quantity_received) FROM purchase_order_lines"
    "           WHERE order_id = po.id), 0) AS quantity_received"
    " FROM purchase_orders po JOIN suppliers s ON s.id = po.supplier_id"
    " JOIN branches br ON br.id = po.branch_id"
)


_STAMP_SQL = {
    "submitted": "UPDATE purchase_orders SET status = ?, submitted_by = ?,"
    " submitted_at = ? WHERE id = ?",
    "approved": "UPDATE purchase_orders SET status = ?, approved_by = ?,"
    " approved_at = ? WHERE id = ?",
}


def _order_money(row: dict[str, Any]) -> dict[str, Any]:
    row["outstanding_cents"] = int(row["total_cents"]) - int(row["received_cents"])
    return add_formatted_cents(row, "total_cents", "received_cents", "outstanding_cents")


def fetch_order(store: Store, order_id: int) -> dict[str, Any]:
    require_positive_id(order_id, field="purchase order id")
    return _order_money(
        fetch_dict(
            store,
            _ORDER_SELECT + " WHERE po.id = ?",
            (order_id,),
            missing=f"purchase order {order_id} does not exist",
        )
    )


def order_lines(store: Store, order_id: int) -> list[dict[str, Any]]:
    rows = fetch_dicts(
        store,
        "SELECT l.id, l.order_id, l.medicine_id, m.sku, m.name, m.unit, l.quantity_ordered,"
        " l.quantity_received, l.quantity_ordered - l.quantity_received AS quantity_outstanding,"
        " l.unit_cost_cents, l.quantity_ordered * l.unit_cost_cents AS line_total_cents,"
        " l.created_at FROM purchase_order_lines l JOIN medicines m ON m.id = l.medicine_id"
        " WHERE l.order_id = ? ORDER BY m.sku",
        (order_id,),
    )
    return [add_formatted_cents(row, "unit_cost_cents", "line_total_cents") for row in rows]


def get_purchase_order(store: Store, order_id: int) -> dict[str, Any]:
    order = fetch_order(store, order_id)
    order["lines"] = order_lines(store, order_id)
    return order


def list_purchase_orders(
    store: Store,
    *,
    status: str | None = None,
    supplier: str | None = None,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    require_choice(status, PO_STATUSES, field="status")
    require_limit(limit)
    supplier_id = get_supplier(store, supplier)["id"] if supplier is not None else None
    branch_id = branch_filter_id(store, branch)
    rows = fetch_dicts(
        store,
        _ORDER_SELECT + " WHERE (? IS NULL OR po.status = ?) AND (? IS NULL OR po.supplier_id = ?)"
        " AND (? IS NULL OR po.branch_id = ?) ORDER BY po.id DESC LIMIT ?",
        (status, status, supplier_id, supplier_id, branch_id, branch_id, limit),
    )
    return [_order_money(row) for row in rows]


def create_purchase_order(
    store: Store,
    *,
    actor: str,
    supplier: str,
    branch: str | int | None = None,
    expected_on: str | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    expected = parse_date(expected_on, field="expected on") if expected_on else None
    if expected is not None and expected < utc_today():
        raise ValidationError("expected on must not be in the past")
    clean_notes = optional_text(notes, field="notes", max_length=500)
    with store.transaction():
        chosen = require_active_supplier(store, supplier)
        site = resolve_branch(store, branch, require_active=True)
        cursor = store.connection.execute(
            "INSERT INTO purchase_orders (supplier_id, branch_id, status, created_by,"
            " expected_on, notes, created_at) VALUES (?, ?, 'draft', ?, ?, ?, ?)",
            (
                chosen["id"],
                site["id"],
                actor,
                expected.isoformat() if expected else None,
                clean_notes,
                now_iso(),
            ),
        )
        order_id = int(cursor.lastrowid or 0)
        audit_now(
            store, actor, "create", "purchase_order", order_id, f"{chosen['code']} {site['code']}"
        )
    return get_purchase_order(store, order_id)


def _draft_order(store: Store, order_id: int, verb: str) -> dict[str, Any]:
    order = fetch_order(store, order_id)
    if order["status"] != "draft":
        raise InvalidStateError(
            f"purchase order {order_id} is {order['status']}; lines can only {verb} in draft"
        )
    return order


def add_purchase_order_line(
    store: Store, *, actor: str, order_id: int, sku: str, quantity: int, unit_cost: str
) -> dict[str, Any]:
    actor = require_actor(actor)
    qty = require_bounded_int(quantity, field="quantity", minimum=1, maximum=1_000_000)
    cents = parse_cents(unit_cost, field="unit cost")
    require_bounded_int(cents, field="unit cost cents", minimum=1, maximum=100_000_000)
    with store.transaction():
        _draft_order(store, order_id, "be added")
        medicine = get_medicine(store, sku)
        insert_or_conflict(
            store,
            "INSERT INTO purchase_order_lines (order_id, medicine_id, quantity_ordered,"
            " unit_cost_cents, created_at) VALUES (?, ?, ?, ?, ?)",
            (order_id, medicine["id"], qty, cents, now_iso()),
            conflict=f"purchase order {order_id} already has a line for {medicine['sku']}",
        )
        audit_now(store, actor, "add_line", "purchase_order", order_id, f"{medicine['sku']} x{qty}")
    return get_purchase_order(store, order_id)


def remove_purchase_order_line(
    store: Store, *, actor: str, order_id: int, sku: str
) -> dict[str, Any]:
    actor = require_actor(actor)
    with store.transaction():
        _draft_order(store, order_id, "be removed")
        medicine = get_medicine(store, sku)
        cursor = store.connection.execute(
            "DELETE FROM purchase_order_lines WHERE order_id = ? AND medicine_id = ?",
            (order_id, medicine["id"]),
        )
        if cursor.rowcount == 0:
            raise NotFoundError(f"purchase order {order_id} has no line for {medicine['sku']}")
        audit_now(store, actor, "remove_line", "purchase_order", order_id, str(medicine["sku"]))
    return get_purchase_order(store, order_id)


def _move_order(
    store: Store,
    *,
    actor: str,
    order_id: int,
    new_status: str,
    stamp_column: str | None = None,
    detail: str | None = None,
) -> dict[str, Any]:
    """One guarded status move; submit/approve also stamp who and when."""
    with store.transaction():
        order = fetch_order(store, order_id)
        require_transition(
            _TRANSITIONS,
            label=f"purchase order {order_id}",
            current=str(order["status"]),
            new_status=new_status,
        )
        if new_status == "submitted" and not order_lines(store, order_id):
            raise InvalidStateError(
                f"purchase order {order_id} has no lines; add a line before submitting"
            )
        if new_status == "approved" and actor in (order["created_by"], order["submitted_by"]):
            raise InvalidStateError(
                "the approver must differ from the creator and the submitter"
                f" (created by {order['created_by']}, submitted by {order['submitted_by']})"
            )
        if stamp_column is not None:
            store.connection.execute(
                _STAMP_SQL[stamp_column], (new_status, actor, now_iso(), order_id)
            )
        else:
            store.connection.execute(
                "UPDATE purchase_orders SET status = ? WHERE id = ?", (new_status, order_id)
            )
        if detail is None:
            audit_order_status(store, actor=actor, order=order, new_status=new_status)
        else:
            audit_now(
                store,
                actor,
                "status",
                "purchase_order",
                order_id,
                f"{order['status']} -> {new_status}: {detail}",
            )
    return get_purchase_order(store, order_id)


def audit_order_status(store: Store, *, actor: str, order: dict[str, Any], new_status: str) -> None:
    """The status-transition audit entry, shared with goods receipt."""
    audit_status(
        store,
        actor=actor,
        entity="purchase_order",
        entity_id=int(order["id"]),
        current=str(order["status"]),
        new_status=new_status,
    )


def _order_step(new_status: str, stamp_column: str) -> Callable[..., dict[str, Any]]:
    """A submit/approve verb: one guarded move stamping who and when."""

    def step(store: Store, *, actor: str, order_id: int) -> dict[str, Any]:
        return _move_order(
            store,
            actor=require_actor(actor),
            order_id=order_id,
            new_status=new_status,
            stamp_column=stamp_column,
        )

    return step


submit_purchase_order = _order_step("submitted", "submitted")
approve_purchase_order = _order_step("approved", "approved")


def cancel_purchase_order(
    store: Store, *, actor: str, order_id: int, reason: str | None = None
) -> dict[str, Any]:
    clean_reason = optional_text(reason, field="reason", max_length=300)
    return _move_order(
        store,
        actor=require_actor(actor),
        order_id=order_id,
        new_status="cancelled",
        detail=clean_reason,
    )
