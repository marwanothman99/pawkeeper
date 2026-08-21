"""Clinical incident reporting: events, review and corrective actions.

An incident is a safety event at one branch - medication,
anaesthesia, surgical, fall, escape, equipment or other - graded
by harm from none/near miss to death, reported by a named staff
member. Review is a second pair of eyes: for severe harm or a
death the reviewer cannot be the reporter. Corrective actions
carry an owner and a due date; an incident's actions can only be
signed complete once it is reviewed and no action is still open,
and no new action can be added after that sign-off. Ageing and
summary reports live in ``vetora.incident_reporting``.
"""

from __future__ import annotations

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import (
    audit_now,
    fetch_filtered,
    insert_created,
    mutation,
    now_iso,
    result_getter,
)
from vetora.common_guards import require_transition
from vetora.errors import InvalidStateError, ValidationError
from vetora.registry import get_animal, require_active_staff
from vetora.results_complaints import (
    IncidentAction,
    IncidentReport,
    incident_action_from_row,
    incident_report_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_date,
    parse_past_or_today,
    past_instant_or_now,
    require_choice,
    require_positive_id,
    require_text,
)

INCIDENT_TYPES = (
    "medication",
    "anaesthesia",
    "surgical",
    "fall",
    "escape",
    "equipment",
    "other",
)
HARM_LEVELS = ("none", "near_miss", "minor", "moderate", "severe", "death")
STATUSES = ("open", "reviewed", "actions_complete")
# Harm at or above this level needs an independent reviewer.
INDEPENDENT_REVIEW_HARM = ("severe", "death")

TRANSITIONS: dict[str, tuple[str, ...]] = {
    "open": ("reviewed",),
    "reviewed": ("actions_complete",),
    "actions_complete": (),
}

INCIDENT_SELECT = (
    "SELECT i.id, i.branch_id, b.code AS branch_code, i.reported_by,"
    " r.full_name AS reporter_name, i.occurred_at, i.incident_type,"
    " i.harm_level, i.animal_id, a.name AS animal_name, i.description,"
    " i.contributing_factors, i.status, i.reviewer_id,"
    " v.full_name AS reviewer_name, i.reviewed_at, i.review_notes,"
    " (SELECT COUNT(*) FROM incident_actions act"
    "  WHERE act.incident_id = i.id AND act.completed_on IS NULL)"
    " AS open_actions, i.created_by, i.created_at"
    " FROM incident_reports i JOIN branches b ON b.id = i.branch_id"
    " JOIN staff r ON r.id = i.reported_by"
    " LEFT JOIN animals a ON a.id = i.animal_id"
    " LEFT JOIN staff v ON v.id = i.reviewer_id"
)

ACTION_SELECT = (
    "SELECT act.id, act.incident_id, i.incident_type, i.harm_level,"
    " act.action, act.owner_staff_id, s.full_name AS owner_name,"
    " i.branch_id, b.code AS branch_code, act.due_on, act.completed_on,"
    " CASE WHEN act.completed_on IS NULL THEN 'open' ELSE 'completed' END"
    " AS status, act.created_by, act.created_at"
    " FROM incident_actions act"
    " JOIN incident_reports i ON i.id = act.incident_id"
    " JOIN branches b ON b.id = i.branch_id"
    " JOIN staff s ON s.id = act.owner_staff_id"
)


def report_incident(
    store: Store,
    *,
    actor: str,
    reported_by: int,
    incident_type: str,
    harm_level: str,
    description: str,
    branch: str | int | None = None,
    occurred_at: str | None = None,
    animal_id: int | None = None,
    contributing_factors: str | None = None,
) -> IncidentReport:
    """Report a safety event; the reporter is named and active."""
    with mutation(store, actor) as actor:
        require_choice(incident_type, INCIDENT_TYPES, field="incident type")
        require_choice(harm_level, HARM_LEVELS, field="harm level")
        clean_description = require_text(description, field="description", max_length=2000)
        clean_factors = optional_text(
            contributing_factors, field="contributing factors", max_length=2000
        )
        require_active_staff(store, reported_by)
        if animal_id is not None:
            require_positive_id(animal_id, field="animal id")
            get_animal(store, animal_id)
        site = resolve_branch(store, branch)
        occurred = past_instant_or_now(occurred_at, field="occurred at")
        incident_id = insert_created(
            store,
            "INSERT INTO incident_reports (branch_id, reported_by, occurred_at,"
            " incident_type, harm_level, animal_id, description,"
            " contributing_factors, status, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)",
            (
                site["id"],
                reported_by,
                occurred,
                incident_type,
                harm_level,
                animal_id,
                clean_description,
                clean_factors,
                actor,
                now_iso(),
            ),
            actor=actor,
            entity="incident_report",
            detail=f"{incident_type}/{harm_level}",
        )
    return get_incident(store, incident_id)


get_incident = result_getter(INCIDENT_SELECT, "i", "incident report", incident_report_from_row)


def list_incidents(
    store: Store,
    *,
    branch: str | int | None = None,
    status: str | None = None,
    incident_type: str | None = None,
    harm_level: str | None = None,
    animal_id: int | None = None,
    reported_by: int | None = None,
    limit: int = 200,
) -> list[IncidentReport]:
    """The incident queue, oldest event first."""
    require_choice(status, STATUSES, field="status")
    require_choice(incident_type, INCIDENT_TYPES, field="incident type")
    require_choice(harm_level, HARM_LEVELS, field="harm level")
    for value, field in ((animal_id, "animal id"), (reported_by, "reported by")):
        if value is not None:
            require_positive_id(value, field=field)
    return fetch_filtered(
        store,
        INCIDENT_SELECT,
        {
            "branch_id": ("i.branch_id = :branch_id", branch_filter_id(store, branch)),
            "status": ("i.status = :status", status),
            "incident_type": ("i.incident_type = :incident_type", incident_type),
            "harm_level": ("i.harm_level = :harm_level", harm_level),
            "animal_id": ("i.animal_id = :animal_id", animal_id),
            "reported_by": ("i.reported_by = :reported_by", reported_by),
        },
        order="i.occurred_at, i.id",
        convert=incident_report_from_row,
        limit=limit,
    )


def review_incident(
    store: Store,
    *,
    actor: str,
    incident_id: int,
    reviewer_id: int,
    review_notes: str | None = None,
    at: str | None = None,
) -> IncidentReport:
    """Review an open incident; severe harm needs another reviewer."""
    with mutation(store, actor) as actor:
        incident = get_incident(store, incident_id)
        require_transition(
            TRANSITIONS, f"incident report {incident_id}", incident["status"], "reviewed"
        )
        reviewer = require_active_staff(store, reviewer_id)
        if (
            incident["harm_level"] in INDEPENDENT_REVIEW_HARM
            and reviewer_id == incident["reported_by"]
        ):
            raise ValidationError(
                f"a {incident['harm_level']} incident cannot be reviewed by its reporter;"
                " an independent reviewer is required"
            )
        stamp = past_instant_or_now(at, field="reviewed at")
        if stamp < incident["occurred_at"]:
            raise ValidationError("reviewed at must not be before the incident occurred")
        clean_notes = optional_text(review_notes, field="review notes", max_length=2000)
        store.connection.execute(
            "UPDATE incident_reports SET status = 'reviewed', reviewer_id = ?,"
            " reviewed_at = ?, review_notes = ? WHERE id = ?",
            (reviewer_id, stamp, clean_notes, incident_id),
        )
        audit_now(store, actor, "review", "incident_report", incident_id, reviewer["full_name"])
    return get_incident(store, incident_id)


def complete_incident_actions(store: Store, *, actor: str, incident_id: int) -> IncidentReport:
    """Sign a reviewed incident's actions complete, none still open."""
    with mutation(store, actor) as actor:
        incident = get_incident(store, incident_id)
        require_transition(
            TRANSITIONS,
            f"incident report {incident_id}",
            incident["status"],
            "actions_complete",
        )
        if incident["open_actions"]:
            raise InvalidStateError(
                f"incident report {incident_id} still has"
                f" {incident['open_actions']} open action(s)"
            )
        store.connection.execute(
            "UPDATE incident_reports SET status = 'actions_complete' WHERE id = ?",
            (incident_id,),
        )
        audit_now(store, actor, "actions_complete", "incident_report", incident_id, "complete")
    return get_incident(store, incident_id)


def add_incident_action(
    store: Store,
    *,
    actor: str,
    incident_id: int,
    action: str,
    owner_staff_id: int,
    due_on: str,
) -> IncidentAction:
    """Agree a corrective action with an owner and a due date."""
    with mutation(store, actor) as actor:
        incident = get_incident(store, incident_id)
        if incident["status"] == "actions_complete":
            raise InvalidStateError(
                f"incident report {incident_id} is actions_complete;" " no new action can be added"
            )
        clean_action = require_text(action, field="action", max_length=1000)
        require_active_staff(store, owner_staff_id)
        due = parse_date(due_on, field="due on")
        if due.isoformat() < incident["occurred_at"][:10]:
            raise ValidationError("due on must not be before the incident occurred")
        action_id = insert_created(
            store,
            "INSERT INTO incident_actions (incident_id, action, owner_staff_id,"
            " due_on, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (incident_id, clean_action, owner_staff_id, due.isoformat(), actor, now_iso()),
            actor=actor,
            entity="incident_action",
            detail=clean_action[:120],
        )
    return get_incident_action(store, action_id)


get_incident_action = result_getter(
    ACTION_SELECT, "act", "incident action", incident_action_from_row
)


def list_incident_actions(
    store: Store,
    *,
    incident_id: int | None = None,
    owner_staff_id: int | None = None,
    status: str | None = None,
    limit: int = 200,
) -> list[IncidentAction]:
    """Corrective actions, soonest due first."""
    require_choice(status, ("open", "completed"), field="status")
    for value, field in ((incident_id, "incident id"), (owner_staff_id, "owner staff id")):
        if value is not None:
            require_positive_id(value, field=field)
    return fetch_filtered(
        store,
        ACTION_SELECT,
        {
            "incident_id": ("act.incident_id = :incident_id", incident_id),
            "owner_staff_id": ("act.owner_staff_id = :owner_staff_id", owner_staff_id),
            "completed": (
                "(act.completed_on IS NOT NULL) = :completed",
                None if status is None else (1 if status == "completed" else 0),
            ),
        },
        order="act.due_on, act.id",
        convert=incident_action_from_row,
        limit=limit,
    )


def complete_incident_action(
    store: Store,
    *,
    actor: str,
    action_id: int,
    completed_on: str | None = None,
) -> IncidentAction:
    """Mark one corrective action done, stamping the date."""
    with mutation(store, actor) as actor:
        row = get_incident_action(store, action_id)
        if row["completed_on"] is not None:
            raise InvalidStateError(
                f"incident action {action_id} was already completed on {row['completed_on']}"
            )
        completed = parse_past_or_today(completed_on, field="completed on")
        incident = get_incident(store, row["incident_id"])
        if completed.isoformat() < incident["occurred_at"][:10]:
            raise ValidationError("completed on must not be before the incident occurred")
        store.connection.execute(
            "UPDATE incident_actions SET completed_on = ? WHERE id = ?",
            (completed.isoformat(), action_id),
        )
        audit_now(store, actor, "complete", "incident_action", action_id, completed.isoformat())
    return get_incident_action(store, action_id)
