"""Laboratory orders and results with reference-range flagging.

An order moves ordered -> collected -> resulted (or cancelled before
results). Results carry the analyte value as reported plus, when
numeric, the reference range it was judged against; the flag is
derived in one place from value and range, never typed by hand, so a
result cannot claim to be normal while sitting outside its range.
"""

from __future__ import annotations

from vetora.clinical import get_visit
from vetora.common import (
    audit_now,
    fetch_filtered,
    fetch_limited,
    fetch_result,
    fetch_results,
    insert_or_conflict,
    now_iso,
    require_same_animal,
    require_transition,
)
from vetora.errors import InvalidStateError, ValidationError
from vetora.registry import get_animal, get_staff
from vetora.results_lab import (
    AbnormalResult,
    LabOrder,
    LabOrderDetail,
    LabResult,
    abnormal_from_row,
    order_from_row,
    result_from_row,
)
from vetora.store import Store
from vetora.validation import (
    instant_or_now,
    optional_text,
    require_actor,
    require_choice,
    require_positive_id,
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
) -> LabOrder:
    actor = require_actor(actor)
    clean_test = require_text(test_name, field="test name", max_length=200)
    clean_sample = require_text(sample_type, field="sample type", max_length=80)
    require_choice(priority, LAB_PRIORITIES, field="priority", include_value=False)
    stamp = instant_or_now(ordered_at, field="ordered at")
    with store.transaction():
        get_animal(store, animal_id)
        get_staff(store, ordered_by)
        if visit_id is not None:
            require_same_animal(get_visit(store, visit_id), animal_id, label="visit")
        order_id = insert_or_conflict(
            store,
            "INSERT INTO lab_orders (animal_id, visit_id, test_name, sample_type,"
            " priority, status, ordered_by, ordered_at, created_at)"
            " VALUES (?, ?, ?, ?, ?, 'ordered', ?, ?, ?)",
            (animal_id, visit_id, clean_test, clean_sample, priority, ordered_by, stamp, now_iso()),
            conflict="lab order conflicts with an existing record",
        )
        audit_now(store, actor, "order", "lab_order", order_id, clean_test)
    return get_lab_order(store, order_id)


def get_lab_order(store: Store, order_id: int) -> LabOrder:
    require_positive_id(order_id, field="lab order id")
    return fetch_result(
        store,
        _SELECT + " WHERE o.id = ?",
        (order_id,),
        missing=f"lab order {order_id} does not exist",
        convert=order_from_row,
    )


def list_lab_orders(
    store: Store,
    *,
    animal_id: int | None = None,
    status: str | None = None,
    priority: str | None = None,
    limit: int = 200,
) -> list[LabOrder]:
    require_choice(status, LAB_STATUSES, field="status", include_value=False)
    require_choice(priority, LAB_PRIORITIES, field="priority", include_value=False)
    return fetch_filtered(
        store,
        _SELECT,
        {
            "animal_id": ("o.animal_id = :animal_id", animal_id),
            "status": ("o.status = :status", status),
            "priority": ("o.priority = :priority", priority),
        },
        order="CASE o.priority WHEN 'urgent' THEN 0 ELSE 1 END, o.ordered_at, o.id",
        convert=order_from_row,
        limit=limit,
    )


def _transition(store: Store, order_id: int, new_status: str) -> LabOrder:
    order = get_lab_order(store, order_id)
    require_transition(TRANSITIONS, f"lab order {order_id}", order["status"], new_status)
    return order


def collect_lab_sample(
    store: Store, *, actor: str, order_id: int, collected_at: str | None = None
) -> LabOrder:
    actor = require_actor(actor)
    stamp = instant_or_now(collected_at, field="collected at")
    with store.transaction():
        order = _transition(store, order_id, "collected")
        if stamp < order["ordered_at"]:
            raise ValidationError("collected at must not be before the order")
        store.connection.execute(
            "UPDATE lab_orders SET status = 'collected', collected_at = ? WHERE id = ?",
            (stamp, order_id),
        )
        audit_now(store, actor, "collect", "lab_order", order_id, "")
    return get_lab_order(store, order_id)


def cancel_lab_order(store: Store, *, actor: str, order_id: int) -> LabOrder:
    actor = require_actor(actor)
    with store.transaction():
        _transition(store, order_id, "cancelled")
        store.connection.execute(
            "UPDATE lab_orders SET status = 'cancelled' WHERE id = ?", (order_id,)
        )
        audit_now(store, actor, "cancel", "lab_order", order_id, "")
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
) -> LabResult:
    """Record one analyte result; the first result results the order."""
    actor = require_actor(actor)
    clean_analyte = require_text(analyte, field="analyte", max_length=120)
    clean_value = require_text(value, field="value", max_length=200)
    clean_unit = optional_text(unit, field="unit", max_length=32)
    if reference_low is not None and reference_high is not None and reference_high < reference_low:
        raise ValidationError("reference high must not be below reference low")
    stamp = instant_or_now(resulted_at, field="resulted at")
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
        audit_now(store, actor, "result", "lab_order", order_id, f"{clean_analyte}: {flag}")
    return fetch_result(
        store,
        _RESULT_SELECT + " WHERE id = ?",
        (result_id,),
        missing=f"lab result {result_id} does not exist",
        convert=result_from_row,
    )


def lab_order_detail(store: Store, order_id: int) -> LabOrderDetail:
    order = get_lab_order(store, order_id)
    results = fetch_results(
        store,
        _RESULT_SELECT + " WHERE order_id = ? ORDER BY id",
        (order_id,),
        convert=result_from_row,
    )
    return {"order": order, "results": results}


def abnormal_results(store: Store, *, limit: int = 200) -> list[AbnormalResult]:
    """Every non-normal result, newest first, with animal and owner."""
    return fetch_limited(
        store,
        "SELECT r.id AS result_id, r.order_id, o.test_name, o.animal_id,"
        " a.name AS animal_name, ow.full_name AS owner_name, ow.email AS owner_email,"
        " r.analyte, r.value_text, r.numeric_value, r.unit, r.reference_low,"
        " r.reference_high, r.flag, r.resulted_at"
        " FROM lab_results r JOIN lab_orders o ON o.id = r.order_id"
        " JOIN animals a ON a.id = o.animal_id JOIN owners ow ON ow.id = a.owner_id"
        " WHERE r.flag != 'normal' ORDER BY r.resulted_at DESC, r.id DESC",
        (),
        abnormal_from_row,
        limit,
    )
