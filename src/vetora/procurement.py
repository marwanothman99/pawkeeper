"""Purchase orders: ordering stock before it runs out.

An order is drafted for one supplier and one branch, edited only
while draft, submitted with at least one line, and approved by
someone who neither created nor submitted it. Cancelling is
possible until goods arrive; after that the order is a receiving
record (``procurement_receipt``) and can only complete. Reads and
SQL-derived totals live in ``vetora.procurement_queries`` and are
re-exported here, so existing importers keep one address.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from vetora.branches import resolve_branch
from vetora.common import audit_now, audit_status, insert_or_conflict, now_iso, require_transition
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.inventory import get_medicine
from vetora.money import parse_cents
from vetora.procurement_queries import (
    PO_STATUSES,
    fetch_order,
    get_purchase_order,
    list_purchase_orders,
    order_lines,
)
from vetora.procurement_suppliers import require_active_supplier
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_date,
    require_actor,
    require_bounded_int,
    utc_today,
)

__all__ = [
    "PO_STATUSES",
    "add_purchase_order_line",
    "approve_purchase_order",
    "audit_order_status",
    "cancel_purchase_order",
    "create_purchase_order",
    "fetch_order",
    "get_purchase_order",
    "list_purchase_orders",
    "order_lines",
    "remove_purchase_order_line",
    "submit_purchase_order",
]

_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "draft": ("submitted", "cancelled"),
    "submitted": ("approved", "cancelled"),
    "approved": ("partially_received", "received", "cancelled"),
    "partially_received": ("partially_received", "received"),
    "received": (),
    "cancelled": (),
}


_STAMP_SQL = {
    "submitted": "UPDATE purchase_orders SET status = ?, submitted_by = ?,"
    " submitted_at = ? WHERE id = ?",
    "approved": "UPDATE purchase_orders SET status = ?, approved_by = ?,"
    " approved_at = ? WHERE id = ?",
}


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
