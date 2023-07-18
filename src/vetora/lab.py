"""Laboratory orders and results with reference-range flagging.

An order moves ordered -> collected -> resulted (or cancelled before
results). Results carry the analyte value as reported plus, when
numeric, the reference range it was judged against; the flag is
derived in one place from value and range, never typed by hand, so a
result cannot claim to be normal while sitting outside its range.
"""

from __future__ import annotations

from typing import Any

from vetora.clinical import get_visit
from vetora.common import insert_or_conflict, now_iso, row_dict
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.registry import get_animal, get_staff
from vetora.store import Store
from vetora.validation import (
    format_instant,
    optional_text,
    parse_instant,
    require_actor,
    require_text,
)

LAB_STATUSES = ("ordered", "collected", "resulted", "cancelled")
LAB_PRIORITIES = ("routine", "urgent")
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "ordered": ("collected", "cancelled"),
    "collected": ("resulted", "cancelled"),
    "resulted": (),
    "cancelled": (),
}

_SELECT = (
    "SELECT o.id, o.animal_id, a.name AS animal_name, a.owner_id, o.visit_id,"
    " o.test_name, o.sample_type, o.priority, o.status, o.ordered_by,"
    " s.full_name AS ordered_by_name, o.ordered_at, o.collected_at, o.created_at,"
    " (SELECT COUNT(*) FROM lab_results r WHERE r.order_id = o.id) AS result_count,"
    " (SELECT COUNT(*) FROM lab_results r WHERE r.order_id = o.id"
    "   AND r.flag != 'normal') AS abnormal_count"
    " FROM lab_orders o JOIN animals a ON a.id = o.animal_id"
    " JOIN staff s ON s.id = o.ordered_by"
)


def _stamp(value: str | None, field: str) -> str:
    return format_instant(parse_instant(value, field=field)) if value else now_iso()


_RESULT_SELECT = (
    "SELECT id, order_id, analyte, value_text, numeric_value, unit, reference_low,"
    " reference_high, flag, resulted_by, resulted_at, created_at FROM lab_results"
)


def order_lab_test(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    test_name: str,
    sample_type: str,
    ordered_by: int,
    visit_id: int | None = None,
    priority: str = "routine",
    ordered_at: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    clean_test = require_text(test_name, field="test name", max_length=200)
    clean_sample = require_text(sample_type, field="sample type", max_length=80)
    if priority not in LAB_PRIORITIES:
        raise ValidationError(f"priority must be one of {', '.join(LAB_PRIORITIES)}")
    stamp = _stamp(ordered_at, "ordered at")
    with store.transaction():
        get_animal(store, animal_id)
        get_staff(store, ordered_by)
        if visit_id is not None:
            visit = get_visit(store, visit_id)
            if visit["animal_id"] != animal_id:
                raise ValidationError("visit is for a different animal")
        order_id = insert_or_conflict(
            store,
            "INSERT INTO lab_orders (animal_id, visit_id, test_name, sample_type,"
            " priority, status, ordered_by, ordered_at, created_at)"
            " VALUES (?, ?, ?, ?, ?, 'ordered', ?, ?, ?)",
            (animal_id, visit_id, clean_test, clean_sample, priority, ordered_by, stamp, now_iso()),
            conflict="lab order conflicts with an existing record",
        )
        store.audit(actor, "order", "lab_order", order_id, clean_test, now_iso())
    return get_lab_order(store, order_id)


def get_lab_order(store: Store, order_id: int) -> dict[str, Any]:
    if order_id <= 0:
        raise ValidationError("lab order id must be a positive id")
    row = store.connection.execute(_SELECT + " WHERE o.id = ?", (order_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"lab order {order_id} does not exist")
    return row_dict(row)


def list_lab_orders(
    store: Store,
    *,
    animal_id: int | None = None,
    status: str | None = None,
    priority: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    if status is not None and status not in LAB_STATUSES:
        raise ValidationError(f"status must be one of {', '.join(LAB_STATUSES)}")
    if priority is not None and priority not in LAB_PRIORITIES:
        raise ValidationError(f"priority must be one of {', '.join(LAB_PRIORITIES)}")
    if limit <= 0:
        raise ValidationError("limit must be positive")
    rows = store.connection.execute(
        _SELECT + " WHERE (? IS NULL OR o.animal_id = ?)"
        " AND (? IS NULL OR o.status = ?)"
        " AND (? IS NULL OR o.priority = ?)"
        " ORDER BY CASE o.priority WHEN 'urgent' THEN 0 ELSE 1 END, o.ordered_at, o.id"
        " LIMIT ?",
        (animal_id, animal_id, status, status, priority, priority, limit),
    ).fetchall()
    return [row_dict(row) for row in rows]


def _transition(store: Store, order_id: int, new_status: str) -> dict[str, Any]:
    order = get_lab_order(store, order_id)
    allowed = TRANSITIONS[str(order["status"])]
    if new_status not in allowed:
        raise InvalidStateError(
            f"lab order {order_id} is {order['status']} and cannot become {new_status}"
            + (f"; allowed: {', '.join(allowed)}" if allowed else "; it is final")
        )
    return order


def collect_lab_sample(
    store: Store, *, actor: str, order_id: int, collected_at: str | None = None
) -> dict[str, Any]:
    actor = require_actor(actor)
    stamp = _stamp(collected_at, "collected at")
    with store.transaction():
        order = _transition(store, order_id, "collected")
        if stamp < str(order["ordered_at"]):
            raise ValidationError("collected at must not be before the order")
        store.connection.execute(
            "UPDATE lab_orders SET status = 'collected', collected_at = ? WHERE id = ?",
            (stamp, order_id),
        )
        store.audit(actor, "collect", "lab_order", order_id, "", now_iso())
    return get_lab_order(store, order_id)


def cancel_lab_order(store: Store, *, actor: str, order_id: int) -> dict[str, Any]:
    actor = require_actor(actor)
    with store.transaction():
        _transition(store, order_id, "cancelled")
        store.connection.execute(
            "UPDATE lab_orders SET status = 'cancelled' WHERE id = ?", (order_id,)
        )
        store.audit(actor, "cancel", "lab_order", order_id, "", now_iso())
    return get_lab_order(store, order_id)


def _flag(
    numeric_value: float | None,
    reference_low: float | None,
    reference_high: float | None,
    abnormal: bool,
) -> str:
    if numeric_value is not None:
        if reference_low is not None and numeric_value < reference_low:
            return "low"
        if reference_high is not None and numeric_value > reference_high:
            return "high"
        return "normal"
    return "abnormal" if abnormal else "normal"


def add_lab_result(
    store: Store,
    *,
    actor: str,
    order_id: int,
    analyte: str,
    value: str,
    resulted_by: int,
    numeric_value: float | None = None,
    unit: str | None = None,
    reference_low: float | None = None,
    reference_high: float | None = None,
    abnormal: bool = False,
    resulted_at: str | None = None,
) -> dict[str, Any]:
    """Record one analyte result; the first result results the order."""
    actor = require_actor(actor)
    clean_analyte = require_text(analyte, field="analyte", max_length=120)
    clean_value = require_text(value, field="value", max_length=200)
    clean_unit = optional_text(unit, field="unit", max_length=32)
    if reference_low is not None and reference_high is not None and reference_high < reference_low:
        raise ValidationError("reference high must not be below reference low")
    stamp = _stamp(resulted_at, "resulted at")
    flag = _flag(numeric_value, reference_low, reference_high, abnormal)
    with store.transaction():
        order = get_lab_order(store, order_id)
        if order["status"] not in ("collected", "resulted"):
            raise InvalidStateError(
                f"lab order {order_id} is {order['status']}; collect the sample first"
            )
        get_staff(store, resulted_by)
        result_id = insert_or_conflict(
            store,
            "INSERT INTO lab_results (order_id, analyte, value_text, numeric_value, unit,"
            " reference_low, reference_high, flag, resulted_by, resulted_at, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                order_id,
                clean_analyte,
                clean_value,
                numeric_value,
                clean_unit,
                reference_low,
                reference_high,
                flag,
                resulted_by,
                stamp,
                now_iso(),
            ),
            conflict=f"analyte {clean_analyte} already has a result on order {order_id}",
        )
        store.connection.execute(
            "UPDATE lab_orders SET status = 'resulted' WHERE id = ?", (order_id,)
        )
        store.audit(actor, "result", "lab_order", order_id, f"{clean_analyte}: {flag}", now_iso())
    row = store.connection.execute(_RESULT_SELECT + " WHERE id = ?", (result_id,)).fetchone()
    return row_dict(row)


def lab_order_detail(store: Store, order_id: int) -> dict[str, Any]:
    order = get_lab_order(store, order_id)
    rows = store.connection.execute(
        _RESULT_SELECT + " WHERE order_id = ? ORDER BY id", (order_id,)
    ).fetchall()
    return {"order": order, "results": [row_dict(row) for row in rows]}


def abnormal_results(store: Store, *, limit: int = 200) -> list[dict[str, Any]]:
    """Every non-normal result, newest first, with animal and owner."""
    if limit <= 0:
        raise ValidationError("limit must be positive")
    rows = store.connection.execute(
        "SELECT r.id AS result_id, r.order_id, o.test_name, o.animal_id,"
        " a.name AS animal_name, ow.full_name AS owner_name, ow.email AS owner_email,"
        " r.analyte, r.value_text, r.numeric_value, r.unit, r.reference_low,"
        " r.reference_high, r.flag, r.resulted_at"
        " FROM lab_results r JOIN lab_orders o ON o.id = r.order_id"
        " JOIN animals a ON a.id = o.animal_id JOIN owners ow ON ow.id = a.owner_id"
        " WHERE r.flag != 'normal' ORDER BY r.resulted_at DESC, r.id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [row_dict(row) for row in rows]
