"""Chronic conditions registry: diagnosis, target range, reviews.
A condition is one long-lived diagnosis being managed for one
animal. It moves ``active <-> remission`` (a relapse is remission
returning to active) and either state can resolve, which is final
and needs the reason and date recorded. Resolved conditions refuse
new readings, schedules and flares; a recurrence is a new row.

The optional target range is for one metric in one unit, bounds in
integer milli-units (value x 1000); readings are judged against it
only when metric and unit both match. Reviews recur every
``review_interval_days`` from the last review (or diagnosis).
Readings/flares: ``chronic_monitoring``; schedules/adherence:
``chronic_medication``/``chronic_adherence``.
"""

from __future__ import annotations

from datetime import timedelta

from vetora.chronic_metrics import require_metric_unit, require_value_milli
from vetora.common import (
    audit_now,
    audit_status,
    fetch_result,
    fetch_results,
    insert_or_conflict,
    now_iso,
    require_transition,
)
from vetora.errors import InvalidStateError, ValidationError
from vetora.registry import get_animal, require_active_veterinarian
from vetora.results_chronic import (
    ChronicCondition,
    ReviewDueCondition,
    condition_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_text,
    overdue_days,
    parse_as_of,
    parse_date,
    require_actor,
    require_bounded_int,
    require_choice,
    require_limit,
    require_not_future,
    require_positive_id,
    utc_today,
)

CONDITION_CODES = ("diabetes", "ckd", "hyperthyroid", "epilepsy", "arthritis", "other")
CONDITION_STATUSES = ("active", "remission", "resolved")
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "active": ("remission", "resolved"),
    "remission": ("active", "resolved"),
    "resolved": (),
}
DEFAULT_REVIEW_INTERVAL_DAYS = 90

CONDITION_SELECT = (
    "SELECT c.id, c.animal_id, a.name AS animal_name, c.condition_code,"
    " c.label, c.diagnosed_on, c.diagnosed_by,"
    " s.full_name AS diagnosed_by_name, c.stage, c.status,"
    " c.status_reason, c.status_on, c.target_metric, c.target_unit,"
    " c.target_low_milli, c.target_high_milli, c.review_interval_days,"
    " c.next_review_on, c.notes, c.created_by, c.created_at"
    " FROM chronic_conditions c JOIN animals a ON a.id = c.animal_id"
    " JOIN staff s ON s.id = c.diagnosed_by"
)


def _target(
    target_metric: str | None,
    target_unit: str | None,
    target_low_milli: int | None,
    target_high_milli: int | None,
) -> tuple[str | None, str | None, int | None, int | None]:
    given = (target_metric, target_unit, target_low_milli, target_high_milli)
    if all(value is None for value in given):
        return given
    if (
        target_metric is None
        or target_unit is None
        or target_low_milli is None
        or target_high_milli is None
    ):
        raise ValidationError("target metric, unit, low and high are given together or not at all")
    unit = require_metric_unit(target_metric, target_unit)
    low = require_value_milli(target_metric, target_low_milli, field="target low milli")
    high = require_value_milli(target_metric, target_high_milli, field="target high milli")
    if low >= high:
        raise ValidationError("target low must be below target high")
    return target_metric, unit, low, high


def create_condition(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    condition_code: str,
    diagnosed_on: str,
    diagnosed_by: int,
    label: str | None = None,
    stage: str | None = None,
    target_metric: str | None = None,
    target_unit: str | None = None,
    target_low_milli: int | None = None,
    target_high_milli: int | None = None,
    review_interval_days: int = DEFAULT_REVIEW_INTERVAL_DAYS,
    next_review_on: str | None = None,
    notes: str | None = None,
) -> ChronicCondition:
    actor = require_actor(actor)
    require_choice(condition_code, CONDITION_CODES, field="condition code")
    clean_label = optional_text(label, field="label", max_length=120)
    if condition_code == "other" and clean_label is None:
        raise ValidationError("an 'other' condition needs a label naming it")
    diagnosed = require_not_future(
        parse_date(diagnosed_on, field="diagnosed on"), field="diagnosed on"
    )
    interval = require_bounded_int(
        review_interval_days, field="review interval days", minimum=1, maximum=3650
    )
    review = (
        parse_date(next_review_on, field="next review on")
        if next_review_on
        else diagnosed + timedelta(days=interval)
    )
    if review < diagnosed:
        raise ValidationError("next review on must not be before the diagnosis")
    metric, unit, low, high = _target(
        target_metric, target_unit, target_low_milli, target_high_milli
    )
    clean_stage = optional_text(stage, field="stage", max_length=60)
    clean_notes = optional_text(notes, field="notes", max_length=2000)
    with store.transaction():
        get_animal(store, animal_id)
        require_active_veterinarian(store, diagnosed_by)
        condition_id = insert_or_conflict(
            store,
            "INSERT INTO chronic_conditions (animal_id, condition_code,"
            " label, diagnosed_on, diagnosed_by, stage, status,"
            " target_metric, target_unit, target_low_milli,"
            " target_high_milli, review_interval_days, next_review_on,"
            " notes, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                animal_id,
                condition_code,
                clean_label,
                diagnosed.isoformat(),
                diagnosed_by,
                clean_stage,
                metric,
                unit,
                low,
                high,
                interval,
                review.isoformat(),
                clean_notes,
                actor,
                now_iso(),
            ),
            conflict=(
                f"animal {animal_id} already has an open {condition_code} condition"
                + (f" labelled {clean_label}" if clean_label else "")
            ),
        )
        audit_now(store, actor, "create", "chronic_condition", condition_id, condition_code)
    return get_condition(store, condition_id)


def get_condition(store: Store, condition_id: int) -> ChronicCondition:
    require_positive_id(condition_id, field="chronic condition id")
    return fetch_result(
        store,
        CONDITION_SELECT + " WHERE c.id = ?",
        (condition_id,),
        missing=f"chronic condition {condition_id} does not exist",
        convert=condition_from_row,
    )


def require_open_condition(store: Store, condition_id: int) -> ChronicCondition:
    """A condition still being managed; resolved records are closed."""
    condition = get_condition(store, condition_id)
    if condition["status"] == "resolved":
        raise InvalidStateError(
            f"chronic condition {condition_id} is resolved; its record is closed"
        )
    return condition


def list_conditions(
    store: Store,
    *,
    animal_id: int | None = None,
    status: str | None = None,
    condition_code: str | None = None,
    limit: int = 200,
) -> list[ChronicCondition]:
    require_choice(status, CONDITION_STATUSES, field="status", include_value=False)
    require_choice(condition_code, CONDITION_CODES, field="condition code", include_value=False)
    require_limit(limit)
    return fetch_results(
        store,
        CONDITION_SELECT + " WHERE (:animal IS NULL OR c.animal_id = :animal)"
        " AND (:status IS NULL OR c.status = :status)"
        " AND (:code IS NULL OR c.condition_code = :code)"
        " ORDER BY c.next_review_on, c.id LIMIT :limit",
        {"animal": animal_id, "status": status, "code": condition_code, "limit": limit},
        convert=condition_from_row,
    )


def change_condition_status(
    store: Store,
    *,
    actor: str,
    condition_id: int,
    new_status: str,
    reason: str | None = None,
    on: str | None = None,
) -> ChronicCondition:
    """Move active/remission/resolved; resolving needs reason and date."""
    actor = require_actor(actor)
    require_choice(new_status, CONDITION_STATUSES, field="status", include_value=False)
    clean_reason = optional_text(reason, field="reason", max_length=500)
    if new_status == "resolved" and (clean_reason is None or on is None):
        raise ValidationError("resolving a condition needs a reason and a date (--on)")
    day = require_not_future(parse_date(on, field="on"), field="on") if on else utc_today()
    with store.transaction():
        condition = get_condition(store, condition_id)
        require_transition(
            TRANSITIONS,
            label=f"chronic condition {condition_id}",
            current=condition["status"],
            new_status=new_status,
        )
        if day < parse_date(condition["diagnosed_on"], field="diagnosed on"):
            raise ValidationError("status date must not be before the diagnosis")
        store.connection.execute(
            "UPDATE chronic_conditions SET status = ?, status_reason = ?,"
            " status_on = ? WHERE id = ?",
            (new_status, clean_reason, day.isoformat(), condition_id),
        )
        audit_status(
            store,
            actor=actor,
            entity="chronic_condition",
            entity_id=condition_id,
            current=condition["status"],
            new_status=new_status,
        )
    return get_condition(store, condition_id)


def review_condition(
    store: Store, *, actor: str, condition_id: int, reviewed_on: str | None = None
) -> ChronicCondition:
    """Record a review; the next falls one interval after this one."""
    actor = require_actor(actor)
    day = (
        require_not_future(parse_date(reviewed_on, field="reviewed on"), field="reviewed on")
        if reviewed_on
        else utc_today()
    )
    with store.transaction():
        condition = require_open_condition(store, condition_id)
        if day < parse_date(condition["diagnosed_on"], field="diagnosed on"):
            raise ValidationError("reviewed on must not be before the diagnosis")
        next_review = day + timedelta(days=condition["review_interval_days"])
        store.connection.execute(
            "UPDATE chronic_conditions SET next_review_on = ? WHERE id = ?",
            (next_review.isoformat(), condition_id),
        )
        audit_now(store, actor, "review", "chronic_condition", condition_id, day.isoformat())
    return get_condition(store, condition_id)


def conditions_review_due(
    store: Store, *, as_of: str | None = None, limit: int = 200
) -> list[ReviewDueCondition]:
    """Open conditions whose review date has arrived, most overdue first."""
    require_limit(limit)
    today = parse_as_of(as_of)
    rows = fetch_results(
        store,
        CONDITION_SELECT + " WHERE c.status != 'resolved'"
        " AND c.next_review_on <= ? ORDER BY c.next_review_on, c.id LIMIT ?",
        (today.isoformat(), limit),
        convert=condition_from_row,
    )
    return [
        {**row, "days_overdue": overdue_days(today, row["next_review_on"], field="next review on")}
        for row in rows
    ]
