"""Recurring care plans: vaccination boosters, treatments, checkups.

A plan repeats every ``interval_days`` from its start date. Completing
an occurrence advances the schedule from the *scheduled* date, not the
completion date, so a late booster does not drift the whole series;
occurrences skipped entirely are counted on the event rather than
silently forgotten. A vaccination plan completed with an administrator
records the vaccination itself in the same transaction.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from vetora.clinical import get_visit
from vetora.common import now_iso, row_dict
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.prices import get_price_item
from vetora.registry import get_animal
from vetora.store import Store
from vetora.vaccinations import record_vaccination
from vetora.validation import optional_text, parse_date, require_actor, require_text

PLAN_KINDS = ("vaccination", "treatment", "checkup", "other")
PLAN_STATUSES = ("active", "paused", "completed", "cancelled")
MAX_INTERVAL_DAYS = 3650
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "active": ("paused", "cancelled", "completed"),
    "paused": ("active", "cancelled"),
    "completed": (),
    "cancelled": (),
}

_SELECT = (
    "SELECT p.id, p.animal_id, a.name AS animal_name, a.owner_id,"
    " o.full_name AS owner_name, o.email AS owner_email, p.kind, p.name,"
    " p.interval_days, p.starts_on, p.next_due_on, p.ends_on, p.status,"
    " p.price_code, p.notes, p.created_at"
    " FROM care_plans p JOIN animals a ON a.id = p.animal_id"
    " JOIN owners o ON o.id = a.owner_id"
)


def create_care_plan(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    kind: str,
    name: str,
    interval_days: int,
    starts_on: str,
    ends_on: str | None = None,
    price_code: str | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    if kind not in PLAN_KINDS:
        raise ValidationError(f"kind must be one of {', '.join(PLAN_KINDS)}, got {kind!r}")
    clean_name = require_text(name, field="name", max_length=200)
    if not 1 <= interval_days <= MAX_INTERVAL_DAYS:
        raise ValidationError(f"interval must be between 1 and {MAX_INTERVAL_DAYS} days")
    start = parse_date(starts_on, field="starts on")
    end = parse_date(ends_on, field="ends on") if ends_on else None
    if end is not None and end < start:
        raise ValidationError("ends on must not be before starts on")
    clean_notes = optional_text(notes, field="notes", max_length=1000)
    with store.transaction():
        get_animal(store, animal_id)
        clean_code = None
        if price_code is not None:
            item = get_price_item(store, price_code)
            if not item["active"]:
                raise InvalidStateError(f"price code {item['code']} is inactive")
            clean_code = str(item["code"])
        cursor = store.connection.execute(
            "INSERT INTO care_plans (animal_id, kind, name, interval_days, starts_on,"
            " next_due_on, ends_on, status, price_code, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)",
            (
                animal_id,
                kind,
                clean_name,
                interval_days,
                start.isoformat(),
                start.isoformat(),
                end.isoformat() if end else None,
                clean_code,
                clean_notes,
                now_iso(),
            ),
        )
        plan_id = int(cursor.lastrowid or 0)
        store.audit(actor, "create", "care_plan", plan_id, clean_name, now_iso())
    return get_care_plan(store, plan_id)


def get_care_plan(store: Store, plan_id: int) -> dict[str, Any]:
    if plan_id <= 0:
        raise ValidationError("care plan id must be a positive id")
    row = store.connection.execute(_SELECT + " WHERE p.id = ?", (plan_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"care plan {plan_id} does not exist")
    return row_dict(row)


def list_care_plans(
    store: Store,
    *,
    animal_id: int | None = None,
    status: str | None = None,
    due_on_or_before: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    if status is not None and status not in PLAN_STATUSES:
        raise ValidationError(f"status must be one of {', '.join(PLAN_STATUSES)}")
    if limit <= 0:
        raise ValidationError("limit must be positive")
    cutoff = (
        parse_date(due_on_or_before, field="due on or before").isoformat()
        if due_on_or_before
        else None
    )
    rows = store.connection.execute(
        _SELECT + " WHERE (? IS NULL OR p.animal_id = ?)"
        " AND (? IS NULL OR p.status = ?)"
        " AND (? IS NULL OR p.next_due_on <= ?)"
        " ORDER BY p.next_due_on, p.id LIMIT ?",
        (animal_id, animal_id, status, status, cutoff, cutoff, limit),
    ).fetchall()
    return [row_dict(row) for row in rows]


def care_plans_due(store: Store, *, on_or_before: str, limit: int = 200) -> list[dict[str, Any]]:
    """Active plans due by a date, oldest first, with owner contact."""
    return list_care_plans(store, status="active", due_on_or_before=on_or_before, limit=limit)


def complete_care_plan(
    store: Store,
    *,
    actor: str,
    plan_id: int,
    completed_on: str,
    visit_id: int | None = None,
    administered_by: int | None = None,
    batch: str | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    """Record one occurrence and advance the schedule without drift."""
    actor = require_actor(actor)
    completed = parse_date(completed_on, field="completed on")
    clean_notes = optional_text(notes, field="notes", max_length=1000)
    with store.transaction():
        plan = get_care_plan(store, plan_id)
        if plan["status"] != "active":
            raise InvalidStateError(
                f"care plan {plan_id} is {plan['status']}; only active plans complete"
            )
        scheduled = parse_date(str(plan["next_due_on"]), field="next due on")
        if completed < parse_date(str(plan["starts_on"]), field="starts on"):
            raise ValidationError("completed on must not be before the plan starts")
        if visit_id is not None:
            visit = get_visit(store, visit_id)
            if visit["animal_id"] != plan["animal_id"]:
                raise ValidationError("visit is for a different animal")
        vaccination_id = None
        if plan["kind"] == "vaccination" and administered_by is not None:
            vaccination = record_vaccination(
                store,
                actor=actor,
                animal_id=int(plan["animal_id"]),
                vaccine=str(plan["name"]),
                administered_on=completed.isoformat(),
                interval_days=int(plan["interval_days"]),
                administered_by=administered_by,
                batch=batch,
                visit_id=visit_id,
            )
            vaccination_id = int(vaccination["id"])
        elif administered_by is not None:
            raise ValidationError("administered by only applies to vaccination plans")
        interval = timedelta(days=int(plan["interval_days"]))
        next_due = scheduled + interval
        missed = 0
        while next_due <= completed:
            missed += 1
            next_due += interval
        ends = parse_date(str(plan["ends_on"]), field="ends on") if plan["ends_on"] else None
        finished = ends is not None and next_due > ends
        cursor = store.connection.execute(
            "INSERT INTO care_plan_events (plan_id, completed_on, scheduled_on,"
            " next_due_on, occurrences_missed, visit_id, vaccination_id, notes, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                plan_id,
                completed.isoformat(),
                scheduled.isoformat(),
                None if finished else next_due.isoformat(),
                missed,
                visit_id,
                vaccination_id,
                clean_notes,
                now_iso(),
            ),
        )
        event_id = int(cursor.lastrowid or 0)
        store.connection.execute(
            "UPDATE care_plans SET next_due_on = ?, status = ? WHERE id = ?",
            (
                next_due.isoformat(),
                "completed" if finished else "active",
                plan_id,
            ),
        )
        store.audit(actor, "complete", "care_plan", plan_id, completed.isoformat(), now_iso())
    event = store.connection.execute(
        "SELECT id, plan_id, completed_on, scheduled_on, next_due_on,"
        " occurrences_missed, visit_id, vaccination_id, notes, created_at"
        " FROM care_plan_events WHERE id = ?",
        (event_id,),
    ).fetchone()
    return {"plan": get_care_plan(store, plan_id), "event": row_dict(event)}


def change_care_plan_status(
    store: Store, *, actor: str, plan_id: int, new_status: str
) -> dict[str, Any]:
    actor = require_actor(actor)
    if new_status not in PLAN_STATUSES:
        raise ValidationError(f"status must be one of {', '.join(PLAN_STATUSES)}")
    with store.transaction():
        plan = get_care_plan(store, plan_id)
        allowed = TRANSITIONS[str(plan["status"])]
        if new_status not in allowed:
            raise InvalidStateError(
                f"care plan {plan_id} is {plan['status']} and cannot become {new_status}"
                + (f"; allowed: {', '.join(allowed)}" if allowed else "; it is final")
            )
        store.connection.execute(
            "UPDATE care_plans SET status = ? WHERE id = ?", (new_status, plan_id)
        )
        store.audit(
            actor,
            "status",
            "care_plan",
            plan_id,
            f"{plan['status']} -> {new_status}",
            now_iso(),
        )
    return get_care_plan(store, plan_id)


def care_plan_history(store: Store, *, plan_id: int) -> list[dict[str, Any]]:
    get_care_plan(store, plan_id)
    rows = store.connection.execute(
        "SELECT id, plan_id, completed_on, scheduled_on, next_due_on,"
        " occurrences_missed, visit_id, vaccination_id, notes, created_at"
        " FROM care_plan_events WHERE plan_id = ? ORDER BY id",
        (plan_id,),
    ).fetchall()
    return [row_dict(row) for row in rows]
