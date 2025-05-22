"""Nutrition and weight-management plans, and the weight history.

A plan is one veterinarian's prescription for one animal: a goal
(lose, gain or maintain), start and target weights, a daily calorie
allowance and the food and grams that deliver it, reviewed on a date.
At most one plan per animal is active at a time (a partial unique
index, not just a domain check); a paused plan does not block a new
one, and resuming into a clash refuses as a conflict.

Weight entries are append-only: there is no edit or delete. A second
entry for the same animal on the same day supersedes the first for
progress purposes (the correction path), while both rows stay in the
history. An entry recorded without a plan attaches to the animal's
active plan when there is one, so progress needs no bookkeeping from
the person weighing the animal; otherwise it is standalone history.
Entries live in ``vetora.nutrition_weights``; progress maths and
plan reviews live in ``vetora.nutrition_progress``.
"""

from __future__ import annotations

import sqlite3

from vetora.common import (
    audit_now,
    audit_status,
    fetch_result,
    fetch_results,
    insert_or_conflict,
    now_iso,
    require_transition,
)
from vetora.errors import ConflictError, InvalidStateError, ValidationError
from vetora.registry import get_animal, require_active_veterinarian
from vetora.results_nutrition import (
    NutritionPlan,
    WeightEntry,
    nutrition_plan_from_row,
    weight_entry_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_date,
    require_actor,
    require_bounded_int,
    require_choice,
    require_limit,
    require_positive_id,
    require_text,
)

GOALS = ("lose", "gain", "maintain")
PLAN_STATUSES = ("active", "achieved", "paused", "cancelled")
WEIGHT_SOURCES = ("visit", "manual", "service")
# Maintain means staying within 2% of the start (and, at achievement,
# of the target); the same tolerance judges both ends of the plan.
MAINTAIN_TOLERANCE_PERCENT = 2
MIN_WEIGHT_GRAMS = 10
MAX_WEIGHT_GRAMS = 2_000_000
MAX_DAILY_KCAL = 50_000
MAX_GRAMS_PER_DAY = 50_000
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "active": ("paused", "achieved", "cancelled"),
    "paused": ("active", "cancelled"),
    "achieved": (),
    "cancelled": (),
}

PLAN_SELECT = (
    "SELECT p.id, p.animal_id, a.name AS animal_name, a.owner_id,"
    " o.full_name AS owner_name, o.email AS owner_email,"
    " p.veterinarian_id, s.full_name AS veterinarian_name, p.goal,"
    " p.start_weight_grams, p.target_weight_grams, p.daily_kcal,"
    " p.food_name, p.grams_per_day, p.starts_on, p.review_on, p.status,"
    " p.created_by, p.created_at, p.closed_by, p.closed_at, p.closed_reason"
    " FROM nutrition_plans p JOIN animals a ON a.id = p.animal_id"
    " JOIN owners o ON o.id = a.owner_id JOIN staff s ON s.id = p.veterinarian_id"
)
ENTRY_SELECT = (
    "SELECT w.id, w.animal_id, a.name AS animal_name, w.plan_id,"
    " w.recorded_on, w.weight_grams, w.body_condition_score,"
    " w.recorded_by, w.source, w.visit_id, w.created_at"
    " FROM weight_entries w JOIN animals a ON a.id = w.animal_id"
)


def weight_grams_bounded(value: int, *, field: str) -> int:
    return require_bounded_int(
        value, field=field, minimum=MIN_WEIGHT_GRAMS, maximum=MAX_WEIGHT_GRAMS
    )


def _within_tolerance(weight: int, reference: int) -> bool:
    return abs(weight - reference) * 100 <= reference * MAINTAIN_TOLERANCE_PERCENT


def _check_goal_direction(goal: str, start: int, target: int) -> None:
    if goal == "lose" and target >= start:
        raise ValidationError("a lose plan needs a target below the start weight")
    if goal == "gain" and target <= start:
        raise ValidationError("a gain plan needs a target above the start weight")
    if goal == "maintain" and not _within_tolerance(target, start):
        raise ValidationError(
            f"a maintain plan needs a target within {MAINTAIN_TOLERANCE_PERCENT}%"
            " of the start weight"
        )


def target_reached(plan: NutritionPlan, latest_weight_grams: int) -> bool:
    """Whether a weight crosses (or, for maintain, holds) the target."""
    target = plan["target_weight_grams"]
    if plan["goal"] == "lose":
        return latest_weight_grams <= target
    if plan["goal"] == "gain":
        return latest_weight_grams >= target
    return _within_tolerance(latest_weight_grams, target)


def create_nutrition_plan(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    veterinarian_id: int,
    goal: str,
    start_weight_grams: int,
    target_weight_grams: int,
    daily_kcal: int,
    food_name: str,
    grams_per_day: int,
    starts_on: str,
    review_on: str,
) -> NutritionPlan:
    actor = require_actor(actor)
    require_choice(goal, GOALS, field="goal")
    start_weight = weight_grams_bounded(start_weight_grams, field="start weight grams")
    target_weight = weight_grams_bounded(target_weight_grams, field="target weight grams")
    _check_goal_direction(goal, start_weight, target_weight)
    require_bounded_int(daily_kcal, field="daily kcal", minimum=1, maximum=MAX_DAILY_KCAL)
    require_bounded_int(grams_per_day, field="grams per day", minimum=1, maximum=MAX_GRAMS_PER_DAY)
    clean_food = require_text(food_name, field="food name", max_length=200)
    starts = parse_date(starts_on, field="starts on")
    review = parse_date(review_on, field="review on")
    if review < starts:
        raise ValidationError("review on must not be before starts on")
    with store.transaction():
        get_animal(store, animal_id)
        require_active_veterinarian(store, veterinarian_id)
        plan_id = insert_or_conflict(
            store,
            "INSERT INTO nutrition_plans (animal_id, veterinarian_id, goal,"
            " start_weight_grams, target_weight_grams, daily_kcal, food_name,"
            " grams_per_day, starts_on, review_on, status, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)",
            (
                animal_id,
                veterinarian_id,
                goal,
                start_weight,
                target_weight,
                daily_kcal,
                clean_food,
                grams_per_day,
                starts.isoformat(),
                review.isoformat(),
                actor,
                now_iso(),
            ),
            conflict=f"animal {animal_id} already has an active nutrition plan",
        )
        audit_now(store, actor, "create", "nutrition_plan", plan_id, f"{goal} {clean_food}")
    return get_nutrition_plan(store, plan_id)


def get_nutrition_plan(store: Store, plan_id: int) -> NutritionPlan:
    require_positive_id(plan_id, field="nutrition plan id")
    return fetch_result(
        store,
        PLAN_SELECT + " WHERE p.id = ?",
        (plan_id,),
        missing=f"nutrition plan {plan_id} does not exist",
        convert=nutrition_plan_from_row,
    )


def list_nutrition_plans(
    store: Store,
    *,
    animal_id: int | None = None,
    status: str | None = None,
    goal: str | None = None,
    limit: int = 200,
) -> list[NutritionPlan]:
    require_choice(status, PLAN_STATUSES, field="status")
    require_choice(goal, GOALS, field="goal")
    require_limit(limit)
    return fetch_results(
        store,
        PLAN_SELECT + " WHERE (:animal IS NULL OR p.animal_id = :animal)"
        " AND (:status IS NULL OR p.status = :status)"
        " AND (:goal IS NULL OR p.goal = :goal)"
        " ORDER BY p.review_on, p.id LIMIT :limit",
        {"animal": animal_id, "status": status, "goal": goal, "limit": limit},
        convert=nutrition_plan_from_row,
    )


def plan_entries(store: Store, plan_id: int) -> list[WeightEntry]:
    """A plan's entries collapsed to one weight per day, oldest first.

    Same-day entries supersede in recording order, so the last row
    written for a date is that date's weight; the superseded rows
    remain visible through ``nutrition_weights.list_weight_entries``.
    """
    rows = fetch_results(
        store,
        ENTRY_SELECT + " WHERE w.plan_id = ? ORDER BY w.recorded_on, w.id",
        (plan_id,),
        convert=weight_entry_from_row,
    )
    by_date: dict[str, WeightEntry] = {}
    for row in rows:
        by_date[row["recorded_on"]] = row
    return [by_date[day] for day in sorted(by_date)]


def _require_achievable(store: Store, plan: NutritionPlan) -> None:
    entries = plan_entries(store, plan["id"])
    if not entries:
        raise InvalidStateError(
            f"nutrition plan {plan['id']} has no recorded weights; it cannot be achieved yet"
        )
    latest = entries[-1]["weight_grams"]
    if not target_reached(plan, latest):
        raise InvalidStateError(
            f"latest weight {latest}g has not reached the {plan['goal']}"
            f" target of {plan['target_weight_grams']}g"
        )


def change_nutrition_plan_status(
    store: Store, *, actor: str, plan_id: int, new_status: str, reason: str | None = None
) -> NutritionPlan:
    actor = require_actor(actor)
    require_choice(new_status, PLAN_STATUSES, field="status")
    clean_reason = optional_text(reason, field="reason", max_length=500)
    with store.transaction():
        plan = get_nutrition_plan(store, plan_id)
        require_transition(
            TRANSITIONS,
            label=f"nutrition plan {plan_id}",
            current=plan["status"],
            new_status=new_status,
        )
        if new_status == "achieved":
            _require_achievable(store, plan)
        closing = new_status in ("achieved", "cancelled")
        try:
            store.connection.execute(
                "UPDATE nutrition_plans SET status = ?, closed_by = ?,"
                " closed_at = ?, closed_reason = ? WHERE id = ?",
                (
                    new_status,
                    actor if closing else None,
                    now_iso() if closing else None,
                    clean_reason if closing else None,
                    plan_id,
                ),
            )
        except sqlite3.IntegrityError as exc:
            # Resuming while another plan took the active slot.
            raise ConflictError(
                f"animal {plan['animal_id']} already has an active nutrition plan"
            ) from exc
        audit_status(
            store,
            actor=actor,
            entity="nutrition_plan",
            entity_id=plan_id,
            current=plan["status"],
            new_status=new_status,
        )
    return get_nutrition_plan(store, plan_id)
