"""Wellness enrolments: one animal on one screening protocol.

Enrolment checks the protocol is active and the animal matches its
species and life stage on the enrolment date (see ``wellness`` for
the age bands). The first check is due on the enrolment date itself
unless a later due date is given - enrolling is putting the animal
on the list, not evidence a check happened. Enrolments move
``active <-> paused`` and either state can complete or cancel,
which are final. Pausing does not move the due date: a resumed
enrolment that fell due while paused is honestly overdue.
Checks: ``wellness_checks``; compliance: ``wellness_reporting``.
"""

from __future__ import annotations

from vetora.common import (
    audit_now,
    audit_status,
    fetch_result,
    fetch_results,
    insert_or_conflict,
    now_iso,
    require_transition,
    with_days_overdue,
)
from vetora.errors import InvalidStateError, ValidationError
from vetora.registry import get_animal, get_staff
from vetora.results import StaffMember
from vetora.results_wellness import (
    OverdueEnrolment,
    WellnessEnrolment,
    enrolment_from_row,
)
from vetora.store import Store
from vetora.validation import (
    parse_as_of,
    parse_date,
    parse_past_or_today,
    require_actor,
    require_choice,
    require_limit,
    require_positive_id,
)
from vetora.wellness import get_protocol, require_protocol_match

ENROLMENT_STATUSES = ("active", "paused", "completed", "cancelled")
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "active": ("paused", "completed", "cancelled"),
    "paused": ("active", "completed", "cancelled"),
    "completed": (),
    "cancelled": (),
}

ENROLMENT_SELECT = (
    "SELECT e.id, e.animal_id, a.name AS animal_name, a.species,"
    " e.protocol_id, p.code AS protocol_code, e.enrolled_on,"
    " e.next_due_on, e.status, e.enrolled_by,"
    " s.full_name AS enrolled_by_name, b.code AS branch_code,"
    " e.created_by, e.created_at"
    " FROM wellness_enrolments e JOIN animals a ON a.id = e.animal_id"
    " JOIN screening_protocols p ON p.id = e.protocol_id"
    " JOIN staff s ON s.id = e.enrolled_by"
    " JOIN branches b ON b.id = s.branch_id"
)


def require_active_staff(store: Store, staff_id: int) -> StaffMember:
    """A staff member who can still act; shared by wellness records."""
    member = get_staff(store, staff_id)
    if not member["active"]:
        raise InvalidStateError(f"staff member {staff_id} is inactive")
    return member


def enrol_animal(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    protocol_id: int,
    enrolled_by: int,
    enrolled_on: str | None = None,
    next_due_on: str | None = None,
) -> WellnessEnrolment:
    actor = require_actor(actor)
    enrolled = parse_past_or_today(enrolled_on, field="enrolled on")
    due = parse_date(next_due_on, field="next due on") if next_due_on else enrolled
    if due < enrolled:
        raise ValidationError("next due on must not be before the enrolment")
    with store.transaction():
        animal = get_animal(store, animal_id)
        protocol = get_protocol(store, protocol_id)
        if not protocol["active"]:
            raise InvalidStateError(f"protocol {protocol['code']} is inactive")
        require_protocol_match(
            protocol, species=animal["species"], birth_date=animal["birth_date"], on=enrolled
        )
        require_active_staff(store, enrolled_by)
        enrolment_id = insert_or_conflict(
            store,
            "INSERT INTO wellness_enrolments (animal_id, protocol_id, enrolled_on,"
            " next_due_on, status, enrolled_by, created_by, created_at)"
            " VALUES (?, ?, ?, ?, 'active', ?, ?, ?)",
            (
                animal_id,
                protocol_id,
                enrolled.isoformat(),
                due.isoformat(),
                enrolled_by,
                actor,
                now_iso(),
            ),
            conflict=f"animal {animal_id} already has an open enrolment"
            f" on protocol {protocol['code']}",
        )
        audit_now(store, actor, "create", "wellness_enrolment", enrolment_id, protocol["code"])
    return get_enrolment(store, enrolment_id)


def get_enrolment(store: Store, enrolment_id: int) -> WellnessEnrolment:
    require_positive_id(enrolment_id, field="wellness enrolment id")
    return fetch_result(
        store,
        ENROLMENT_SELECT + " WHERE e.id = ?",
        (enrolment_id,),
        missing=f"wellness enrolment {enrolment_id} does not exist",
        convert=enrolment_from_row,
    )


def list_enrolments(
    store: Store,
    *,
    animal_id: int | None = None,
    status: str | None = None,
    limit: int = 200,
) -> list[WellnessEnrolment]:
    require_choice(status, ENROLMENT_STATUSES, field="status", include_value=False)
    require_limit(limit)
    return fetch_results(
        store,
        ENROLMENT_SELECT + " WHERE (:animal IS NULL OR e.animal_id = :animal)"
        " AND (:status IS NULL OR e.status = :status)"
        " ORDER BY e.next_due_on, e.id LIMIT :limit",
        {"animal": animal_id, "status": status, "limit": limit},
        convert=enrolment_from_row,
    )


def change_enrolment_status(
    store: Store, *, actor: str, enrolment_id: int, new_status: str
) -> WellnessEnrolment:
    """Pause, resume, complete or cancel; the last two are final."""
    actor = require_actor(actor)
    require_choice(new_status, ENROLMENT_STATUSES, field="status", include_value=False)
    with store.transaction():
        enrolment = get_enrolment(store, enrolment_id)
        require_transition(
            TRANSITIONS,
            label=f"wellness enrolment {enrolment_id}",
            current=enrolment["status"],
            new_status=new_status,
        )
        store.connection.execute(
            "UPDATE wellness_enrolments SET status = ? WHERE id = ?",
            (new_status, enrolment_id),
        )
        audit_status(
            store,
            actor=actor,
            entity="wellness_enrolment",
            entity_id=enrolment_id,
            current=enrolment["status"],
            new_status=new_status,
        )
    return get_enrolment(store, enrolment_id)


def overdue_enrolments(
    store: Store, *, as_of: str | None = None, limit: int = 200
) -> list[OverdueEnrolment]:
    """Active enrolments whose next check has arrived, most overdue first."""
    require_limit(limit)
    today = parse_as_of(as_of)
    rows = fetch_results(
        store,
        ENROLMENT_SELECT + " WHERE e.status = 'active' AND e.next_due_on <= ?"
        " ORDER BY e.next_due_on, e.id LIMIT ?",
        (today.isoformat(), limit),
        convert=enrolment_from_row,
    )
    return with_days_overdue(rows, today, due_field="next_due_on", field="next due on")
