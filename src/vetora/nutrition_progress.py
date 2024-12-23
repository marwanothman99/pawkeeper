"""Nutrition progress, overdue reviews and the review decision.

Progress is computed from the plan's collapsed daily entries (see
``vetora.nutrition.plan_entries``): change from the start weight,
percent of the goal travelled (honestly, so overshooting reports
over 100; a maintain plan reports ``None`` because staying put is
not a journey), the weekly rate between first and last entry, and
the projected date the target is reached at that rate - ``None``
when there is no rate or it points the wrong way.

A review is the only way to adjust the calorie allowance. It also
continues, pauses or achieves the plan; achieving is gated on the
latest recorded weight actually crossing the target, exactly as the
direct ``achieve`` verb is.
"""

from __future__ import annotations

import math
from datetime import date, timedelta

from vetora.common import audit_status, fetch_result, fetch_results, now_iso
from vetora.errors import InvalidStateError, ValidationError
from vetora.nutrition import (
    MAX_DAILY_KCAL,
    PLAN_SELECT,
    get_nutrition_plan,
    plan_entries,
    target_reached,
)
from vetora.registry import require_active_veterinarian
from vetora.results_nutrition import (
    NutritionPlan,
    OverdueReview,
    PlanProgress,
    PlanReview,
    PlanReviewResult,
    WeightEntry,
    nutrition_plan_from_row,
    plan_review_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_date,
    require_actor,
    require_bounded_int,
    require_choice,
    require_limit,
    utc_today,
)

REVIEW_DECISIONS = ("continue", "adjust", "achieve", "pause")
_REVIEW_SELECT = (
    "SELECT r.id, r.plan_id, r.reviewed_on, r.reviewer_id,"
    " s.full_name AS reviewer_name, r.decision, r.new_daily_kcal,"
    " r.next_review_on, r.notes, r.created_at FROM plan_reviews r"
    " JOIN staff s ON s.id = r.reviewer_id"
)


def _entry_day(entry: WeightEntry) -> date:
    return parse_date(entry["recorded_on"], field="recorded on")


def _as_of_day(as_of: str | None) -> date:
    return parse_date(as_of, field="as of") if as_of else utc_today()


def _projected_date(plan: NutritionPlan, entries: list[WeightEntry], latest: int) -> str | None:
    if not entries:
        return None
    last_day = _entry_day(entries[-1])
    if target_reached(plan, latest):
        return last_day.isoformat()
    if plan["goal"] == "maintain" or len(entries) < 2:
        return None
    first_day = _entry_day(entries[0])
    span_days = (last_day - first_day).days
    travelled = latest - entries[0]["weight_grams"]
    remaining = plan["target_weight_grams"] - latest
    if span_days <= 0 or travelled == 0 or (remaining > 0) != (travelled > 0):
        return None
    days_needed = math.ceil(abs(remaining) * span_days / abs(travelled))
    return (last_day + timedelta(days=days_needed)).isoformat()


def plan_progress(store: Store, *, plan_id: int, as_of: str | None = None) -> PlanProgress:
    plan = get_nutrition_plan(store, plan_id)
    entries = plan_entries(store, plan_id)
    start = plan["start_weight_grams"]
    target = plan["target_weight_grams"]
    latest = entries[-1]["weight_grams"] if entries else start
    today = _as_of_day(as_of)
    weekly_rate: float | None = None
    if len(entries) >= 2:
        first_day = _entry_day(entries[0])
        last_day = _entry_day(entries[-1])
        span_days = (last_day - first_day).days
        if span_days > 0:
            change = latest - entries[0]["weight_grams"]
            weekly_rate = round(change * 7 / span_days, 1)
    percent = (
        None if plan["goal"] == "maintain" else round((latest - start) * 100 / (target - start), 2)
    )
    return {
        "plan_id": plan_id,
        "animal_id": plan["animal_id"],
        "animal_name": plan["animal_name"],
        "goal": plan["goal"],
        "status": plan["status"],
        "start_weight_grams": start,
        "target_weight_grams": target,
        "latest_weight_grams": latest,
        "latest_recorded_on": entries[-1]["recorded_on"] if entries else None,
        "entries": len(entries),
        "change_grams": latest - start,
        "remaining_grams": (target - latest) if target >= start else (latest - target),
        "percent_of_goal": percent,
        "weekly_rate_grams": weekly_rate,
        "projected_target_on": _projected_date(plan, entries, latest),
        "target_reached": bool(entries) and target_reached(plan, latest),
        "daily_kcal": plan["daily_kcal"],
        "review_on": plan["review_on"],
        "review_overdue": plan["status"] == "active" and plan["review_on"] < today.isoformat(),
    }


def overdue_reviews(
    store: Store, *, as_of: str | None = None, limit: int = 200
) -> list[OverdueReview]:
    """Active plans whose review date has passed, most overdue first."""
    require_limit(limit)
    today = _as_of_day(as_of)
    plans = fetch_results(
        store,
        PLAN_SELECT + " WHERE p.status = 'active' AND p.review_on < ?"
        " ORDER BY p.review_on, p.id LIMIT ?",
        (today.isoformat(), limit),
        convert=nutrition_plan_from_row,
    )
    return [
        {
            **plan,
            "days_overdue": (today - parse_date(plan["review_on"], field="review on")).days,
        }
        for plan in plans
    ]


def list_plan_reviews(store: Store, *, plan_id: int) -> list[PlanReview]:
    get_nutrition_plan(store, plan_id)
    return fetch_results(
        store,
        _REVIEW_SELECT + " WHERE r.plan_id = ? ORDER BY r.reviewed_on, r.id",
        (plan_id,),
        convert=plan_review_from_row,
    )


def _get_review(store: Store, review_id: int) -> PlanReview:
    return fetch_result(
        store,
        _REVIEW_SELECT + " WHERE r.id = ?",
        (review_id,),
        missing=f"plan review {review_id} does not exist",
        convert=plan_review_from_row,
    )


def review_nutrition_plan(
    store: Store,
    *,
    actor: str,
    plan_id: int,
    reviewer_id: int,
    reviewed_on: str,
    decision: str,
    new_daily_kcal: int | None = None,
    next_review_on: str | None = None,
    notes: str | None = None,
) -> PlanReviewResult:
    actor = require_actor(actor)
    require_choice(decision, REVIEW_DECISIONS, field="decision")
    reviewed = parse_date(reviewed_on, field="reviewed on")
    if reviewed > utc_today():
        raise ValidationError("reviewed on must not be in the future")
    next_review = parse_date(next_review_on, field="next review on") if next_review_on else None
    if next_review is not None and next_review < reviewed:
        raise ValidationError("next review on must not be before the review")
    clean_notes = optional_text(notes, field="notes", max_length=1000)
    if decision == "adjust":
        if new_daily_kcal is None:
            raise ValidationError("an adjust review needs a new daily kcal")
        require_bounded_int(
            new_daily_kcal, field="new daily kcal", minimum=1, maximum=MAX_DAILY_KCAL
        )
    elif new_daily_kcal is not None:
        raise ValidationError("new daily kcal only applies to an adjust review")
    with store.transaction():
        plan = get_nutrition_plan(store, plan_id)
        if plan["status"] != "active":
            raise InvalidStateError(
                f"nutrition plan {plan_id} is {plan['status']}; only active plans are reviewed"
            )
        require_active_veterinarian(store, reviewer_id)
        if reviewed < parse_date(plan["starts_on"], field="starts on"):
            raise ValidationError("reviewed on must not be before the plan starts")
        previous = store.connection.execute(
            "SELECT MAX(reviewed_on) FROM plan_reviews WHERE plan_id = ?", (plan_id,)
        ).fetchone()[0]
        if previous is not None and reviewed.isoformat() < str(previous):
            raise ValidationError("reviewed on must not be before the previous review")
        if decision == "adjust" and new_daily_kcal == plan["daily_kcal"]:
            raise ValidationError("new daily kcal must differ from the current allowance")
        if decision == "achieve":
            entries = plan_entries(store, plan_id)
            if not entries or not target_reached(plan, entries[-1]["weight_grams"]):
                raise InvalidStateError(
                    "the latest recorded weight has not reached the target;"
                    " the plan cannot be achieved at this review"
                )
        cursor = store.connection.execute(
            "INSERT INTO plan_reviews (plan_id, reviewed_on, reviewer_id, decision,"
            " new_daily_kcal, next_review_on, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                plan_id,
                reviewed.isoformat(),
                reviewer_id,
                decision,
                new_daily_kcal,
                next_review.isoformat() if next_review else None,
                clean_notes,
                now_iso(),
            ),
        )
        review_id = int(cursor.lastrowid or 0)
        new_status = {"pause": "paused", "achieve": "achieved"}.get(decision, "active")
        closing = new_status == "achieved"
        store.connection.execute(
            "UPDATE nutrition_plans SET daily_kcal = COALESCE(?, daily_kcal),"
            " review_on = COALESCE(?, review_on), status = ?, closed_by = ?,"
            " closed_at = ?, closed_reason = ? WHERE id = ?",
            (
                new_daily_kcal,
                next_review.isoformat() if next_review else None,
                new_status,
                actor if closing else None,
                now_iso() if closing else None,
                clean_notes if closing else None,
                plan_id,
            ),
        )
        store.audit(actor, "review", "nutrition_plan", plan_id, decision, now_iso())
        if new_status != "active":
            audit_status(
                store,
                actor=actor,
                entity="nutrition_plan",
                entity_id=plan_id,
                current="active",
                new_status=new_status,
            )
    return {"plan": get_nutrition_plan(store, plan_id), "review": _get_review(store, review_id)}
