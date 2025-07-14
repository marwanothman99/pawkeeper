"""Behaviour incidents and the open-severe-incident booking guard.

An incident is one event - bite, scratch, lunge, escape, resource
guarding or other - graded 1 (minor) to 5 (severe). Any active staff
member may report one; the reporter is named, because severity 4 or
5 carries duties: follow-up is mandatory (refused without it, never
silently set), the incident stays open until resolved, resolution
is by a different staff member than the reporter so nobody closes
their own severe incident, and while a severe incident is open the
animal cannot be booked into boarding or a service area - the
guard both booking paths call, so the rule cannot drift between
them. Lesser incidents resolve by anyone, reporter included, and
never block a booking.
"""

from __future__ import annotations

from datetime import datetime, timezone

from vetora.common import audit_now, fetch_results, insert_row, now_iso, result_getter
from vetora.errors import ConflictError, InvalidStateError, ValidationError
from vetora.registry import get_animal, require_active_staff
from vetora.results_behaviour import BehaviourIncident, incident_from_row
from vetora.store import Store
from vetora.validation import (
    format_instant,
    instant_or_now,
    optional_text,
    parse_instant,
    require_actor,
    require_bounded_int,
    require_choice,
    require_limit,
)

INCIDENT_KINDS = ("bite", "scratch", "lunge", "escape", "resource_guarding", "other")
SEVERITY_MINIMUM = 1
SEVERITY_MAXIMUM = 5
SEVERE_SEVERITY = 4

INCIDENT_SELECT = (
    "SELECT i.id, i.animal_id, a.name AS animal_name, a.species,"
    " i.occurred_at, i.kind, i.severity, i.context, i.reported_by,"
    " r.full_name AS reported_by_name, i.follow_up_required,"
    " (i.resolved_at IS NULL) AS open, i.resolved_at, i.resolved_by,"
    " v.full_name AS resolved_by_name, i.resolution, i.created_by,"
    " i.created_at FROM behaviour_incidents i"
    " JOIN animals a ON a.id = i.animal_id"
    " JOIN staff r ON r.id = i.reported_by"
    " LEFT JOIN staff v ON v.id = i.resolved_by"
)


def report_incident(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    occurred_at: str,
    kind: str,
    severity: int,
    reported_by: int,
    context: str | None = None,
    follow_up_required: bool = False,
) -> BehaviourIncident:
    actor = require_actor(actor)
    require_choice(kind, INCIDENT_KINDS, field="kind")
    require_bounded_int(
        severity, field="severity", minimum=SEVERITY_MINIMUM, maximum=SEVERITY_MAXIMUM
    )
    occurred = parse_instant(occurred_at, field="occurred at")
    if occurred > datetime.now(timezone.utc):
        raise ValidationError("occurred at must not be in the future")
    if severity >= SEVERE_SEVERITY and not follow_up_required:
        raise ValidationError(
            f"a severity {severity} incident requires follow-up;"
            " pass follow_up_required (--follow-up) so the duty is explicit"
        )
    clean_context = optional_text(context, field="context", max_length=1000)
    with store.transaction():
        get_animal(store, animal_id)
        require_active_staff(store, reported_by)
        incident_id = insert_row(
            store,
            "INSERT INTO behaviour_incidents (animal_id, occurred_at, kind,"
            " severity, context, reported_by, follow_up_required,"
            " created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                animal_id,
                format_instant(occurred),
                kind,
                severity,
                clean_context,
                reported_by,
                1 if follow_up_required else 0,
                actor,
                now_iso(),
            ),
        )
        audit_now(store, actor, "report", "behaviour_incident", incident_id, kind)
    return get_incident(store, incident_id)


get_incident = result_getter(
    INCIDENT_SELECT, "i", "behaviour incident", incident_from_row, id_field="incident id"
)


def list_incidents(
    store: Store,
    *,
    animal_id: int | None = None,
    kind: str | None = None,
    open_only: bool = False,
    limit: int = 200,
) -> list[BehaviourIncident]:
    require_choice(kind, INCIDENT_KINDS, field="kind", include_value=False)
    require_limit(limit)
    if animal_id is not None:
        get_animal(store, animal_id)
    return fetch_results(
        store,
        INCIDENT_SELECT + " WHERE (? IS NULL OR i.animal_id = ?)"
        " AND (? IS NULL OR i.kind = ?)"
        " AND (? = 0 OR i.resolved_at IS NULL)"
        " ORDER BY i.occurred_at, i.id LIMIT ?",
        (animal_id, animal_id, kind, kind, 1 if open_only else 0, limit),
        convert=incident_from_row,
    )


def resolve_incident(
    store: Store,
    *,
    actor: str,
    incident_id: int,
    resolved_by: int,
    at: str | None = None,
    resolution: str | None = None,
) -> BehaviourIncident:
    actor = require_actor(actor)
    resolved_at = instant_or_now(at, field="at")
    if parse_instant(resolved_at, field="at") > datetime.now(timezone.utc):
        raise ValidationError("resolution time must not be in the future")
    clean_resolution = optional_text(resolution, field="resolution", max_length=1000)
    with store.transaction():
        incident = get_incident(store, incident_id)
        if not incident["open"]:
            raise InvalidStateError(
                f"behaviour incident {incident_id} is already resolved"
                f" at {incident['resolved_at']}"
            )
        require_active_staff(store, resolved_by)
        if incident["severity"] >= SEVERE_SEVERITY and resolved_by == incident["reported_by"]:
            raise ValidationError(
                f"a severity {incident['severity']} incident cannot be resolved"
                " by its reporter; another staff member must close it"
            )
        if resolved_at < incident["occurred_at"]:
            raise ValidationError("resolution time must not be before the incident")
        store.connection.execute(
            "UPDATE behaviour_incidents SET resolved_at = ?, resolved_by = ?,"
            " resolution = ? WHERE id = ?",
            (resolved_at, resolved_by, clean_resolution, incident_id),
        )
        audit_now(store, actor, "resolve", "behaviour_incident", incident_id, incident["kind"])
    return get_incident(store, incident_id)


def refuse_open_severe_incident(store: Store, *, animal_id: int, booking: str) -> None:
    """Refuse a boarding/service booking while a severe incident is open.

    The one guard both booking paths call inside their transaction:
    an unresolved severity 4-5 incident means the animal's risk is
    unassessed, so it is not placed with other animals or handlers
    until a second staff member has resolved the incident.
    """
    row = store.connection.execute(
        "SELECT id, kind, severity, occurred_at FROM behaviour_incidents"
        " WHERE animal_id = ? AND severity >= ? AND resolved_at IS NULL"
        " ORDER BY occurred_at, id LIMIT 1",
        (animal_id, SEVERE_SEVERITY),
    ).fetchone()
    if row is not None:
        raise ConflictError(
            f"animal {animal_id} has open severity {row['severity']} behaviour"
            f" incident {row['id']} ({row['kind']} at {row['occurred_at']});"
            f" resolve it before a {booking} booking"
        )
