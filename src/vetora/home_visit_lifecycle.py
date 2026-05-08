"""Home visit lifecycle: depart, arrive, complete, cancel, no-show.

The visit moves ``scheduled -> en_route -> in_progress -> completed``;
cancellation is possible from any non-terminal state (an in-progress
visit can be aborted) and a no-show only before arrival, both with a
reason, and terminal states are final. Timing guards follow the
window the client was promised: departing or cancelling a visit that
has not started closes at the scheduled end, a no-show cannot be
marked before the scheduled start, and completion cannot predate the
scheduled start or the recorded arrival. Early departure and early
arrival are allowed - travel is not the appointment.

Completion requires findings and writes the outcome row in the same
transaction, naming the assigned staff member as recorder; a
follow-up date, when given, is what makes follow-up required and
cannot predate the completion. Actual travel figures may replace the
planning estimates at completion. The verb-specific inputs are
validated as a set, so findings on a cancellation (or a reason on a
departure) refuse rather than being silently dropped.
"""

from __future__ import annotations

from vetora.common import insert_row, mutation, now_iso
from vetora.common_guards import audit_status, require_transition
from vetora.errors import InvalidStateError, ValidationError
from vetora.home_visits import STATUSES, get_home_visit, validate_travel
from vetora.results_home_visits import HomeVisit
from vetora.store import Store
from vetora.validation import (
    format_instant,
    optional_text,
    parse_date,
    parse_instant,
    require_choice,
    require_text,
)

TRANSITIONS: dict[str, tuple[str, ...]] = {
    "scheduled": ("en_route", "cancelled", "no_show"),
    "en_route": ("in_progress", "cancelled", "no_show"),
    "in_progress": ("completed", "cancelled"),
    "completed": (),
    "cancelled": (),
    "no_show": (),
}


def _check_inputs(
    new_status: str,
    *,
    reason: str | None,
    findings: str | None,
    follow_up_by: str | None,
    travel_distance_metres: int | None,
    travel_minutes: int | None,
) -> tuple[str | None, str | None, str | None, int | None, int | None]:
    """Validate the verb-specific inputs; nothing is silently dropped."""
    clean_reason = optional_text(reason, field="reason", max_length=500)
    clean_findings = (
        require_text(findings, field="findings", max_length=2000) if findings is not None else None
    )
    follow_up = (
        parse_date(follow_up_by, field="follow up by").isoformat()
        if follow_up_by is not None
        else None
    )
    distance, minutes = validate_travel(travel_distance_metres, travel_minutes)
    if new_status == "completed" and clean_findings is None:
        raise ValidationError("completing a home visit requires findings")
    if new_status != "completed" and (
        clean_findings is not None
        or follow_up is not None
        or distance is not None
        or minutes is not None
    ):
        raise ValidationError("findings, follow-up and actual travel belong to completion only")
    if new_status in ("cancelled", "no_show") and clean_reason is None:
        raise ValidationError(f"marking a home visit {new_status} requires a reason")
    if new_status not in ("cancelled", "no_show") and clean_reason is not None:
        raise ValidationError("a status reason belongs to cancel or no-show only")
    return clean_reason, clean_findings, follow_up, distance, minutes


def _check_timing(visit: HomeVisit, new_status: str, stamp: str) -> None:
    """The window guards each verb carries; stamps compare as text."""
    visit_id = visit["id"]
    if new_status == "en_route" and stamp >= visit["scheduled_end"]:
        raise InvalidStateError(
            f"home visit {visit_id} window ended at {visit['scheduled_end']};"
            " it cannot depart now, mark it no-show or cancelled instead"
        )
    if new_status == "in_progress" and visit["departed_at"] and stamp < visit["departed_at"]:
        raise InvalidStateError(
            f"home visit {visit_id} departed at {visit['departed_at']};"
            " arrival cannot predate departure"
        )
    if new_status == "completed":
        if stamp < visit["scheduled_start"]:
            raise InvalidStateError(
                f"home visit {visit_id} is scheduled from {visit['scheduled_start']};"
                " it cannot complete before then"
            )
        if visit["arrived_at"] and stamp < visit["arrived_at"]:
            raise InvalidStateError(
                f"home visit {visit_id} arrived at {visit['arrived_at']};"
                " completion cannot predate arrival"
            )
    if new_status == "no_show" and stamp < visit["scheduled_start"]:
        raise InvalidStateError(
            f"home visit {visit_id} starts at {visit['scheduled_start']};"
            " it cannot be a no-show before then"
        )
    if (
        new_status == "cancelled"
        and visit["status"] in ("scheduled", "en_route")
        and stamp >= visit["scheduled_end"]
    ):
        raise InvalidStateError(
            f"home visit {visit_id} window ended at {visit['scheduled_end']};"
            " mark it no-show instead of cancelling"
        )


def transition_home_visit(
    store: Store,
    *,
    actor: str,
    visit_id: int,
    new_status: str,
    at: str | None = None,
    reason: str | None = None,
    findings: str | None = None,
    follow_up_by: str | None = None,
    travel_distance_metres: int | None = None,
    travel_minutes: int | None = None,
) -> HomeVisit:
    with mutation(store, actor) as actor:
        require_choice(new_status, STATUSES, field="status", include_value=False)
        clean_reason, clean_findings, follow_up, distance, minutes = _check_inputs(
            new_status,
            reason=reason,
            findings=findings,
            follow_up_by=follow_up_by,
            travel_distance_metres=travel_distance_metres,
            travel_minutes=travel_minutes,
        )
        moment = parse_instant(at, field="at") if at is not None else None
        stamp = format_instant(moment) if moment is not None else now_iso()
        if follow_up is not None and follow_up < stamp[:10]:
            raise ValidationError("follow up by must not be before the completion date")
        visit = get_home_visit(store, visit_id)
        require_transition(TRANSITIONS, f"home visit {visit_id}", visit["status"], new_status)
        _check_timing(visit, new_status, stamp)
        store.connection.execute(
            "UPDATE home_visits SET status = :status,"
            " departed_at = CASE WHEN :status = 'en_route' THEN :stamp"
            " ELSE departed_at END,"
            " arrived_at = CASE WHEN :status = 'in_progress' THEN :stamp"
            " ELSE arrived_at END,"
            " completed_at = CASE WHEN :status = 'completed' THEN :stamp"
            " ELSE completed_at END,"
            " status_reason = COALESCE(:reason, status_reason),"
            " travel_distance_metres = COALESCE(:distance, travel_distance_metres),"
            " travel_minutes = COALESCE(:minutes, travel_minutes) WHERE id = :id",
            {
                "status": new_status,
                "stamp": stamp,
                "reason": clean_reason,
                "distance": distance,
                "minutes": minutes,
                "id": visit_id,
            },
        )
        if new_status == "completed":
            # The outcome and the completion are one act: a completed
            # visit without findings, or findings on an open visit,
            # must never be observable.
            insert_row(
                store,
                "INSERT INTO home_visit_outcomes (home_visit_id, findings,"
                " follow_up_required, follow_up_by, recorded_by, recorded_at,"
                " created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    visit_id,
                    clean_findings,
                    1 if follow_up is not None else 0,
                    follow_up,
                    visit["staff_id"],
                    stamp,
                    actor,
                    now_iso(),
                ),
            )
        audit_status(store, actor, "home_visit", visit_id, visit["status"], new_status)
    return get_home_visit(store, visit_id)
