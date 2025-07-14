"""Training plans, session logs and progress.

A plan is one goal for one animal, pursued by one method under one
trainer. The trainer is any active staff member - the practice has
no trainer role, and behaviour work is shared across nurses,
receptionists and veterinarians - named on the plan and again on
each session, so cover sessions credit whoever actually ran them.
One open (active or paused) plan per animal and goal: two plans
chasing the same goal split the session history the progress report
reads, so a second is a conflict until the first completes or is
cancelled. Sessions log only against an active plan, never in the
future and never before the plan started, 5 to 240 minutes, scored
0-10 for how the animal did. Progress compares the first three
sessions with the last three and fits a least-squares slope per
session in SQL; with fewer than two sessions there is no slope, and
the averages say so with nulls rather than invented zeroes.
"""

from __future__ import annotations

from vetora.common import (
    audit_now,
    audit_status,
    fetch_results,
    insert_row,
    now_iso,
    require_transition,
    result_getter,
    with_days_overdue,
)
from vetora.errors import ConflictError, InvalidStateError, ValidationError
from vetora.registry import get_animal, require_active_staff
from vetora.results_behaviour import (
    OverdueTrainingPlan,
    TrainingPlan,
    TrainingSession,
    plan_from_row,
    session_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_as_of,
    parse_date,
    parse_past_date,
    require_actor,
    require_bounded_int,
    require_choice,
    require_limit,
    require_text,
)

TRAINING_METHODS = (
    "positive_reinforcement",
    "desensitisation",
    "counter_conditioning",
    "other",
)
PLAN_STATUSES = ("active", "paused", "completed", "cancelled")
OPEN_STATUSES = ("active", "paused")
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "active": ("paused", "completed", "cancelled"),
    "paused": ("active", "completed", "cancelled"),
    "completed": (),
    "cancelled": (),
}
MIN_SESSION_MINUTES = 5
MAX_SESSION_MINUTES = 240
SESSION_SCORE_MINIMUM = 0
SESSION_SCORE_MAXIMUM = 10

PLAN_SELECT = (
    "SELECT p.id, p.animal_id, a.name AS animal_name, a.species,"
    " p.trainer_id, s.full_name AS trainer_name, p.goal, p.method,"
    " p.status, p.starts_on, p.review_on,"
    " (SELECT COUNT(*) FROM training_sessions t WHERE t.plan_id = p.id)"
    "  AS sessions,"
    " (SELECT ROUND(AVG(t.score), 2) FROM training_sessions t"
    "   WHERE t.plan_id = p.id) AS average_score,"
    " (SELECT MAX(t.session_on) FROM training_sessions t"
    "   WHERE t.plan_id = p.id) AS last_session_on,"
    " p.created_by, p.created_at FROM training_plans p"
    " JOIN animals a ON a.id = p.animal_id"
    " JOIN staff s ON s.id = p.trainer_id"
)
SESSION_SELECT = (
    "SELECT t.id, t.plan_id, p.animal_id, a.name AS animal_name, p.goal,"
    " t.session_on, t.duration_minutes, t.location, t.exercises, t.score,"
    " t.trainer_id, s.full_name AS trainer_name, t.notes, t.created_by,"
    " t.created_at FROM training_sessions t"
    " JOIN training_plans p ON p.id = t.plan_id"
    " JOIN animals a ON a.id = p.animal_id"
    " JOIN staff s ON s.id = t.trainer_id"
)


def _refuse_duplicate_open_goal(
    store: Store, *, animal_id: int, goal: str, exclude_plan_id: int | None = None
) -> None:
    clash = store.connection.execute(
        "SELECT id, status FROM training_plans WHERE animal_id = ?"
        " AND status IN ('active', 'paused') AND goal = ? COLLATE NOCASE"
        " AND (? IS NULL OR id != ?) ORDER BY id LIMIT 1",
        (animal_id, goal, exclude_plan_id, exclude_plan_id),
    ).fetchone()
    if clash is not None:
        raise ConflictError(
            f"animal {animal_id} already has {clash['status']} training plan"
            f" {clash['id']} for goal {goal!r}; one open plan per goal, so"
            " complete or cancel it before starting another"
        )


def create_training_plan(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    trainer_id: int,
    goal: str,
    method: str,
    starts_on: str,
    review_on: str,
) -> TrainingPlan:
    actor = require_actor(actor)
    require_choice(method, TRAINING_METHODS, field="method")
    clean_goal = require_text(goal, field="goal", max_length=200)
    starts = parse_date(starts_on, field="starts on")
    review = parse_date(review_on, field="review on")
    if review < starts:
        raise ValidationError("review on must not be before starts on")
    with store.transaction():
        get_animal(store, animal_id)
        require_active_staff(store, trainer_id)
        _refuse_duplicate_open_goal(store, animal_id=animal_id, goal=clean_goal)
        plan_id = insert_row(
            store,
            "INSERT INTO training_plans (animal_id, trainer_id, goal, method,"
            " status, starts_on, review_on, created_by, created_at)"
            " VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?)",
            (
                animal_id,
                trainer_id,
                clean_goal,
                method,
                starts.isoformat(),
                review.isoformat(),
                actor,
                now_iso(),
            ),
        )
        audit_now(store, actor, "create", "training_plan", plan_id, clean_goal)
    return get_training_plan(store, plan_id)


get_training_plan = result_getter(
    PLAN_SELECT, "p", "training plan", plan_from_row, id_field="plan id"
)


def list_training_plans(
    store: Store,
    *,
    animal_id: int | None = None,
    status: str | None = None,
    trainer_id: int | None = None,
    limit: int = 200,
) -> list[TrainingPlan]:
    require_choice(status, PLAN_STATUSES, field="status", include_value=False)
    require_limit(limit)
    if animal_id is not None:
        get_animal(store, animal_id)
    return fetch_results(
        store,
        PLAN_SELECT + " WHERE (? IS NULL OR p.animal_id = ?)"
        " AND (? IS NULL OR p.status = ?)"
        " AND (? IS NULL OR p.trainer_id = ?)"
        " ORDER BY p.starts_on, p.id LIMIT ?",
        (animal_id, animal_id, status, status, trainer_id, trainer_id, limit),
        convert=plan_from_row,
    )


def change_training_plan_status(
    store: Store, *, actor: str, plan_id: int, new_status: str
) -> TrainingPlan:
    actor = require_actor(actor)
    require_choice(new_status, PLAN_STATUSES, field="status", include_value=False)
    with store.transaction():
        plan = get_training_plan(store, plan_id)
        require_transition(TRANSITIONS, f"training plan {plan_id}", plan["status"], new_status)
        if new_status == "active":
            _refuse_duplicate_open_goal(
                store, animal_id=plan["animal_id"], goal=plan["goal"], exclude_plan_id=plan_id
            )
        store.connection.execute(
            "UPDATE training_plans SET status = ? WHERE id = ?", (new_status, plan_id)
        )
        audit_status(store, actor, "training_plan", plan_id, plan["status"], new_status)
    return get_training_plan(store, plan_id)


def overdue_training_plans(
    store: Store, *, as_of: str | None = None, limit: int = 200
) -> list[OverdueTrainingPlan]:
    """Open plans whose review date has arrived, most overdue first."""
    require_limit(limit)
    today = parse_as_of(as_of)
    rows = fetch_results(
        store,
        PLAN_SELECT + " WHERE p.status IN ('active', 'paused')"
        " AND p.review_on <= ? ORDER BY p.review_on, p.id LIMIT ?",
        (today.isoformat(), limit),
        convert=plan_from_row,
    )
    return with_days_overdue(rows, today, due_field="review_on", field="review on")


def log_training_session(
    store: Store,
    *,
    actor: str,
    plan_id: int,
    session_on: str,
    duration_minutes: int,
    exercises: str,
    score: int,
    trainer_id: int,
    location: str | None = None,
    notes: str | None = None,
) -> TrainingSession:
    actor = require_actor(actor)
    session_day = parse_past_date(session_on, field="session on")
    require_bounded_int(
        duration_minutes,
        field="duration minutes",
        minimum=MIN_SESSION_MINUTES,
        maximum=MAX_SESSION_MINUTES,
    )
    require_bounded_int(
        score, field="score", minimum=SESSION_SCORE_MINIMUM, maximum=SESSION_SCORE_MAXIMUM
    )
    clean_exercises = require_text(exercises, field="exercises", max_length=1000)
    clean_location = optional_text(location, field="location", max_length=120)
    clean_notes = optional_text(notes, field="notes", max_length=1000)
    with store.transaction():
        plan = get_training_plan(store, plan_id)
        if plan["status"] != "active":
            raise InvalidStateError(
                f"training plan {plan_id} is {plan['status']}; sessions log"
                " only while a plan is active"
            )
        if session_day < parse_date(plan["starts_on"], field="starts on"):
            raise ValidationError("session on must not be before the plan starts")
        require_active_staff(store, trainer_id)
        session_id = insert_row(
            store,
            "INSERT INTO training_sessions (plan_id, session_on,"
            " duration_minutes, location, exercises, score, trainer_id,"
            " notes, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                plan_id,
                session_day.isoformat(),
                duration_minutes,
                clean_location,
                clean_exercises,
                score,
                trainer_id,
                clean_notes,
                actor,
                now_iso(),
            ),
        )
        audit_now(store, actor, "log", "training_session", session_id, str(score))
    return get_training_session(store, session_id)


get_training_session = result_getter(
    SESSION_SELECT, "t", "training session", session_from_row, id_field="session id"
)


def list_training_sessions(
    store: Store, *, plan_id: int, limit: int = 200
) -> list[TrainingSession]:
    require_limit(limit)
    get_training_plan(store, plan_id)
    return fetch_results(
        store,
        SESSION_SELECT + " WHERE t.plan_id = ? ORDER BY t.session_on, t.id LIMIT ?",
        (plan_id, limit),
        convert=session_from_row,
    )
