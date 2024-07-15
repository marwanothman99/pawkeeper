"""Surgery case lifecycle: status machine, reschedule and discharge.

Discharge is separate from the other transitions because it carries
its own gates: recovery reached, post-op instructions written, an
outcome recorded, no planned anaesthesia drugs left unresolved, and
an optional follow-up appointment plus reminder booked atomically.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from vetora.branches import resolve_branch
from vetora.common import audit_status, now_iso
from vetora.errors import InvalidStateError, ValidationError
from vetora.registry import get_room
from vetora.reminders import create_reminder
from vetora.scheduling import MAX_MINUTES, MIN_MINUTES, book_appointment
from vetora.store import Store
from vetora.surgery import (
    CASE_STATUSES,
    get_case,
    refuse_case_conflicts,
    require_surgery_team,
)
from vetora.validation import (
    format_instant,
    optional_text,
    parse_instant,
    require_actor,
    require_choice,
    require_text,
)

TRANSITIONS: dict[str, tuple[str, ...]] = {
    "scheduled": ("admitted", "cancelled", "postponed"),
    "admitted": ("anaesthetised", "cancelled", "postponed"),
    "anaesthetised": ("in_progress", "cancelled"),
    "in_progress": ("recovery",),
    "recovery": ("discharged",),
    "postponed": ("cancelled",),
    "discharged": (),
    "cancelled": (),
}
OUTCOMES = ("recovered", "complications")
_STAMP_COLUMNS = {
    "admitted": "admitted_at",
    "anaesthetised": "anaesthetised_at",
    "in_progress": "in_progress_at",
    "recovery": "recovery_at",
}


def advance_case(
    store: Store,
    *,
    actor: str,
    case_id: int,
    new_status: str,
    at: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    """Move a case along its lifecycle, except discharge (its own rules)."""
    actor = require_actor(actor)
    require_choice(new_status, CASE_STATUSES, field="status")
    if new_status == "discharged":
        raise ValidationError("discharge needs post-op instructions; use discharge_case")
    stamp = format_instant(parse_instant(at, field="at")) if at else now_iso()
    clean_reason = optional_text(reason, field="reason", max_length=500)
    if new_status in ("cancelled", "postponed") and clean_reason is None:
        raise ValidationError(f"a {new_status} case needs a reason")
    with store.transaction():
        case = get_case(store, case_id)
        allowed = TRANSITIONS[str(case["status"])]
        if new_status not in allowed:
            raise InvalidStateError(
                f"surgery case {case_id} is {case['status']} and cannot"
                f" become {new_status}"
                + (f"; allowed: {', '.join(allowed)}" if allowed else "; it is final")
            )
        if new_status == "anaesthetised" and not case["checklist_complete"]:
            raise InvalidStateError(
                "pre-op checklist incomplete: missing " + ", ".join(case["checklist_missing"])
            )
        column = _STAMP_COLUMNS.get(new_status)
        if column is not None:
            # Column names come from the closed map above, never input.
            store.connection.execute(
                f"UPDATE surgery_cases SET status = ?, {column} = ? WHERE id = ?",  # noqa: S608
                (new_status, stamp, case_id),
            )
        else:
            store.connection.execute(
                "UPDATE surgery_cases SET status = ?, status_reason = ? WHERE id = ?",
                (new_status, clean_reason, case_id),
            )
        audit_status(
            store,
            actor=actor,
            entity="surgery_case",
            entity_id=case_id,
            current=str(case["status"]),
            new_status=new_status,
        )
    return get_case(store, case_id)


def reschedule_case(
    store: Store,
    *,
    actor: str,
    case_id: int,
    starts_at: str,
    duration_minutes: int | None = None,
) -> dict[str, Any]:
    """Move a scheduled/postponed case, re-checking team, branch, clashes."""
    actor = require_actor(actor)
    start = parse_instant(starts_at, field="starts at")
    with store.transaction():
        case = get_case(store, case_id)
        if case["status"] not in ("scheduled", "postponed"):
            raise InvalidStateError(
                f"surgery case {case_id} is {case['status']};"
                " only scheduled or postponed cases can move"
            )
        old_start = parse_instant(str(case["starts_at"]), field="starts at")
        old_end = parse_instant(str(case["ends_at"]), field="ends at")
        minutes = duration_minutes or int((old_end - old_start).total_seconds() // 60)
        if not MIN_MINUTES <= minutes <= MAX_MINUTES:
            raise ValidationError(
                f"duration must be between {MIN_MINUTES} and {MAX_MINUTES} minutes"
            )
        end = start + timedelta(minutes=minutes)
        if case["status"] == "scheduled" and start == old_start and end == old_end:
            raise ValidationError("the new slot is the current slot; nothing to move")
        theatre = get_room(store, int(case["theatre_room_id"]))
        resolve_branch(store, int(theatre["branch_id"]), require_active=True)
        require_surgery_team(
            store,
            surgeon_id=int(case["surgeon_id"]),
            anaesthetist_id=int(case["anaesthetist_id"]),
            theatre=theatre,
            start=start,
            end=end,
        )
        refuse_case_conflicts(store, case, start, end, exclude=case_id)
        store.connection.execute(
            "UPDATE surgery_cases SET starts_at = ?, ends_at = ?,"
            " status = 'scheduled', status_reason = NULL WHERE id = ?",
            (format_instant(start), format_instant(end), case_id),
        )
        store.audit(actor, "reschedule", "surgery_case", case_id, format_instant(start), now_iso())
    return get_case(store, case_id)


def discharge_case(
    store: Store,
    *,
    actor: str,
    case_id: int,
    instructions: str,
    outcome: str = "recovered",
    at: str | None = None,
    follow_up_at: str | None = None,
    follow_up_room_id: int | None = None,
    follow_up_duration_minutes: int = 30,
) -> dict[str, Any]:
    """Discharge from recovery with instructions, outcome and follow-up.

    A requested follow-up books a real appointment with the surgeon
    and queues its reminder in the same transaction: if the slot
    clashes, the discharge itself rolls back rather than discharging
    with a follow-up that does not exist.
    """
    actor = require_actor(actor)
    clean_instructions = require_text(instructions, field="post-op instructions", max_length=2000)
    require_choice(outcome, OUTCOMES, field="outcome")
    stamp = format_instant(parse_instant(at, field="at")) if at else now_iso()
    if (follow_up_at is None) != (follow_up_room_id is None):
        raise ValidationError("give both a follow-up time and room, or neither")
    with store.transaction():
        case = get_case(store, case_id)
        if case["status"] != "recovery":
            raise InvalidStateError(
                f"surgery case {case_id} is {case['status']};"
                " only a case in recovery can be discharged"
            )
        planned = store.connection.execute(
            "SELECT COUNT(*) FROM anaesthesia_drugs WHERE case_id = ? AND status = 'planned'",
            (case_id,),
        ).fetchone()[0]
        if int(planned):
            raise InvalidStateError(
                f"surgery case {case_id} still has {planned} planned drug(s);"
                " administer or cancel them before discharge"
            )
        follow_up_id = None
        if follow_up_at is not None and follow_up_room_id is not None:
            appointment = book_appointment(
                store,
                actor=actor,
                animal_id=int(case["animal_id"]),
                veterinarian_id=int(case["surgeon_id"]),
                room_id=follow_up_room_id,
                starts_at=follow_up_at,
                duration_minutes=follow_up_duration_minutes,
                reason=f"post-op follow-up for surgery case {case_id}",
            )
            follow_up_id = int(appointment["id"])
            create_reminder(
                store,
                kind="surgery_followup",
                entity="surgery_case",
                entity_id=case_id,
                owner_id=int(case["owner_id"]),
                due_at=str(appointment["starts_at"]),
                message=(
                    f"Post-op follow-up for {case['animal_name']}" f" at {appointment['starts_at']}"
                ),
                dedupe_key=f"surgery_followup:{case_id}:{follow_up_id}",
            )
        store.connection.execute(
            "UPDATE surgery_cases SET status = 'discharged', discharged_at = ?,"
            " post_op_instructions = ?, outcome = ?, follow_up_appointment_id = ?"
            " WHERE id = ?",
            (stamp, clean_instructions, outcome, follow_up_id, case_id),
        )
        store.audit(actor, "discharge", "surgery_case", case_id, outcome, now_iso())
    return get_case(store, case_id)
