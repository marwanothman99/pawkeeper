"""Purchase-order reads: the order row, its lines and listings.

Totals are SQL-derived cents (ordered, received, outstanding), never
stored, so a header can never disagree with its lines. Writing -
drafting, line edits and the status lifecycle - lives in
``pawkeeper.procurement``; goods receipt in ``procurement_receipt``.
"""

from __future__ import annotations

from typing import Any

from pawkeeper.branches import branch_filter_id
from pawkeeper.common import fetch_dict, fetch_dicts
from pawkeeper.money import add_formatted_cents
from pawkeeper.procurement_suppliers import get_supplier
from pawkeeper.store import Store
from pawkeeper.validation import require_choice, require_limit, require_positive_id

PO_STATUSES = ("draft", "submitted", "approved", "partially_received", "received", "cancelled")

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
