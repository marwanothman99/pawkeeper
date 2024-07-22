"""Appointment scheduling with cross-entity conflict detection.

An appointment occupies three resources at once - the veterinarian, the
room and the animal - and a clash on any of them refuses the booking.
Cancelled and no-show appointments free their slot; completed ones keep it,
because they really happened. Surgery cases occupy the same resources
(surgeon, anaesthetist, theatre, animal) and tele consults occupy the
veterinarian and animal, so one shared conflict check covers all three
tables: an appointment cannot double-book a surgeon or a veterinarian
mid-tele-consult, and neither can double-book a consulting veterinarian. Overlap is half-open:
an appointment ending
at 10:00 and another starting at 10:00 do not conflict. The room must be
at the veterinarian's home branch (see ``vetora.branches``), unless that
branch enforces its rota (see ``vetora.rota``): then a published shift
covering the appointment is the authority, and a visiting veterinarian
with such a shift may book there. Rescheduling re-checks the same rule.
An appointment's branch is its room's branch either way.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from vetora.branches import branch_filter_id, require_same_branch, resolve_branch
from vetora.common import audit_status, fetch_row
from vetora.common import now_iso as _now
from vetora.errors import InvalidStateError, ValidationError
from vetora.registry import get_animal, get_room, require_active_veterinarian
from vetora.resource_conflicts import refuse_resource_conflicts
from vetora.rota import require_rota_coverage
from vetora.store import Store
from vetora.validation import (
    format_instant,
    parse_instant,
    require_actor,
    require_choice,
    require_limit,
    require_text,
    utc_midnight,
)

STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "booked": ("checked_in", "cancelled", "no_show"),
    "checked_in": ("completed", "cancelled"),
    "completed": (),
    "cancelled": (),
    "no_show": (),
}
MIN_MINUTES = 5
MAX_MINUTES = 12 * 60

_SELECT = (
    "SELECT ap.id, ap.animal_id, a.name AS animal_name, ap.veterinarian_id,"
    " s.full_name AS veterinarian_name, ap.room_id, r.name AS room_name,"
    " r.branch_id, b.code AS branch_code,"
    " ap.starts_at, ap.ends_at, ap.reason, ap.status, ap.created_at"
    " FROM appointments ap"
    " JOIN animals a ON a.id = ap.animal_id"
    " JOIN staff s ON s.id = ap.veterinarian_id"
    " JOIN rooms r ON r.id = ap.room_id JOIN branches b ON b.id = r.branch_id"
)


def book_appointment(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    veterinarian_id: int,
    room_id: int,
    starts_at: str,
    duration_minutes: int,
    reason: str,
) -> dict[str, Any]:
    actor = require_actor(actor)
    clean_reason = require_text(reason, field="reason", max_length=300)
    start = parse_instant(starts_at, field="starts at")
    if not MIN_MINUTES <= duration_minutes <= MAX_MINUTES:
        raise ValidationError(f"duration must be between {MIN_MINUTES} and {MAX_MINUTES} minutes")
    end = start + timedelta(minutes=duration_minutes)
    with store.transaction():
        get_animal(store, animal_id)
        veterinarian = require_active_veterinarian(store, veterinarian_id)
        room = get_room(store, room_id)
        resolve_branch(store, int(room["branch_id"]), require_active=True)
        # A rota-enforced branch books against published shifts, which
        # is what lets a visiting veterinarian work there; elsewhere
        # the home-branch rule stands exactly as before.
        if not require_rota_coverage(
            store,
            staff_id=veterinarian_id,
            branch_id=int(room["branch_id"]),
            start=start,
            end=end,
        ):
            require_same_branch(veterinarian, room)
        refuse_resource_conflicts(
            store,
            animal_id=animal_id,
            staff=((veterinarian_id, "veterinarian"),),
            room_id=room_id,
            start=start,
            end=end,
        )
        cursor = store.connection.execute(
            "INSERT INTO appointments (animal_id, veterinarian_id, room_id, starts_at,"
            " ends_at, reason, status, created_at) VALUES (?, ?, ?, ?, ?, ?, 'booked', ?)",
            (
                animal_id,
                veterinarian_id,
                room_id,
                format_instant(start),
                format_instant(end),
                clean_reason,
                _now(),
            ),
        )
        appointment_id = int(cursor.lastrowid or 0)
        store.audit(actor, "book", "appointment", appointment_id, clean_reason, _now())
    return get_appointment(store, appointment_id)


def get_appointment(store: Store, appointment_id: int) -> dict[str, Any]:
    if appointment_id <= 0:
        raise ValidationError("appointment id must be a positive id")
    row = fetch_row(
        store,
        _SELECT + " WHERE ap.id = ?",
        (appointment_id,),
        missing=f"appointment {appointment_id} does not exist",
    )
    return dict(row)


def list_appointments(
    store: Store,
    *,
    status: str | None = None,
    veterinarian_id: int | None = None,
    on_date: str | None = None,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    require_choice(status, STATUSES, field="status")
    require_limit(limit)
    day_start = day_end = None
    if on_date is not None:
        start = utc_midnight(on_date)
        day_start = format_instant(start)
        day_end = format_instant(start + timedelta(days=1))
    branch_id = branch_filter_id(store, branch)
    return [
        dict(row)
        for row in store.connection.execute(
            _SELECT + " WHERE (? IS NULL OR ap.status = ?)"
            " AND (? IS NULL OR ap.veterinarian_id = ?)"
            " AND (? IS NULL OR r.branch_id = ?)"
            " AND (? IS NULL OR (ap.starts_at >= ? AND ap.starts_at < ?))"
            " ORDER BY ap.starts_at, ap.id LIMIT ?",
            (
                status,
                status,
                veterinarian_id,
                veterinarian_id,
                branch_id,
                branch_id,
                day_start,
                day_start,
                day_end,
                limit,
            ),
        ).fetchall()
    ]


def change_status(
    store: Store, *, actor: str, appointment_id: int, new_status: str
) -> dict[str, Any]:
    actor = require_actor(actor)
    require_choice(new_status, STATUSES, field="status")
    with store.transaction():
        current = get_appointment(store, appointment_id)
        allowed = TRANSITIONS[current["status"]]
        if new_status not in allowed:
            raise InvalidStateError(
                f"appointment {appointment_id} is {current['status']} and cannot"
                f" become {new_status}"
                + (f"; allowed: {', '.join(allowed)}" if allowed else "; it is final")
            )
        store.connection.execute(
            "UPDATE appointments SET status = ? WHERE id = ?", (new_status, appointment_id)
        )
        audit_status(
            store,
            actor=actor,
            entity="appointment",
            entity_id=appointment_id,
            current=str(current["status"]),
            new_status=new_status,
        )
    return get_appointment(store, appointment_id)


def reschedule_appointment(
    store: Store,
    *,
    actor: str,
    appointment_id: int,
    starts_at: str,
    duration_minutes: int | None = None,
) -> dict[str, Any]:
    """Move a booked appointment, re-checking every resource conflict.

    The appointment keeps its animal, veterinarian, room and reason;
    only the slot (and optionally its length) changes. Checked-in or
    finished appointments are history and refuse to move.
    """
    actor = require_actor(actor)
    start = parse_instant(starts_at, field="starts at")
    with store.transaction():
        current = get_appointment(store, appointment_id)
        if current["status"] != "booked":
            raise InvalidStateError(
                f"appointment {appointment_id} is {current['status']};"
                " only booked appointments can move"
            )
        old_start = parse_instant(str(current["starts_at"]), field="starts at")
        old_end = parse_instant(str(current["ends_at"]), field="ends at")
        minutes = duration_minutes
        if minutes is None:
            minutes = int((old_end - old_start).total_seconds() // 60)
        if not MIN_MINUTES <= minutes <= MAX_MINUTES:
            raise ValidationError(
                f"duration must be between {MIN_MINUTES} and {MAX_MINUTES} minutes"
            )
        end = start + timedelta(minutes=minutes)
        if start == old_start and end == old_end:
            raise ValidationError("the new slot is the current slot; nothing to move")
        require_rota_coverage(
            store,
            staff_id=int(current["veterinarian_id"]),
            branch_id=int(current["branch_id"]),
            start=start,
            end=end,
        )
        refuse_resource_conflicts(
            store,
            animal_id=int(current["animal_id"]),
            staff=((int(current["veterinarian_id"]), "veterinarian"),),
            room_id=int(current["room_id"]),
            start=start,
            end=end,
            exclude_appointment_id=appointment_id,
        )
        store.connection.execute(
            "UPDATE appointments SET starts_at = ?, ends_at = ? WHERE id = ?",
            (format_instant(start), format_instant(end), appointment_id),
        )
        store.audit(
            actor,
            "reschedule",
            "appointment",
            appointment_id,
            f"{current['starts_at']} -> {format_instant(start)}",
            _now(),
        )
    return get_appointment(store, appointment_id)
