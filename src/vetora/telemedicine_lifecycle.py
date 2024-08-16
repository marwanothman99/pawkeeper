"""Tele consult lifecycle: start, complete, cancel, no-show, fail.

Windows: a no-show can only be marked at or after the scheduled
start, and cancellation closes at the scheduled end (after that the
consult either happened, was a no-show, or failed). Starting
re-checks the consent gate even from ``ready``, and a video or chat
consult needs a meeting reference by then; phone does not. Completion
requires an outcome and may flag that follow-up is required. The
verb-specific inputs are validated as a set, so an outcome on a
cancellation (or a reason on a start) refuses rather than being
silently dropped.
"""

from __future__ import annotations

from typing import Any

from vetora.common import audit_status, now_iso, require_transition
from vetora.errors import InvalidStateError, ValidationError
from vetora.store import Store
from vetora.telemedicine import (
    STATUSES,
    consent_gate_satisfied,
    get_tele_consult,
    latest_consent_statuses,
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
    "scheduled": ("in_progress", "cancelled", "no_show", "failed"),
    "consent_pending": ("cancelled", "no_show", "failed"),
    "ready": ("in_progress", "cancelled", "no_show", "failed"),
    "in_progress": ("completed", "failed"),
    "completed": (),
    "cancelled": (),
    "no_show": (),
    "failed": (),
}


def _check_transition_inputs(
    new_status: str,
    *,
    outcome: str | None,
    reason: str | None,
    follow_up_required: bool,
    meeting_ref: str | None,
) -> tuple[str | None, str | None, str | None]:
    """Validate the verb-specific inputs; nothing is silently dropped."""
    clean_outcome = (
        require_text(outcome, field="outcome", max_length=1000) if outcome is not None else None
    )
    clean_reason = optional_text(reason, field="reason", max_length=500)
    clean_ref = optional_text(meeting_ref, field="meeting ref", max_length=500)
    if new_status == "completed" and clean_outcome is None:
        raise ValidationError("completing a tele consult requires an outcome")
    if new_status != "completed" and (clean_outcome is not None or follow_up_required):
        raise ValidationError("outcome and follow-up belong to completion only")
    if new_status == "failed" and clean_reason is None:
        raise ValidationError("failing a tele consult requires a reason")
    if new_status not in ("cancelled", "no_show", "failed") and clean_reason is not None:
        raise ValidationError("a status reason belongs to cancel, no-show or fail only")
    if new_status != "in_progress" and clean_ref is not None:
        raise ValidationError("a meeting ref can only be set when starting")
    return clean_outcome, clean_reason, clean_ref


def transition_tele_consult(
    store: Store,
    *,
    actor: str,
    consult_id: int,
    new_status: str,
    at: str | None = None,
    outcome: str | None = None,
    reason: str | None = None,
    follow_up_required: bool = False,
    meeting_ref: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    require_choice(new_status, STATUSES, field="status")
    clean_outcome, clean_reason, clean_ref = _check_transition_inputs(
        new_status,
        outcome=outcome,
        reason=reason,
        follow_up_required=follow_up_required,
        meeting_ref=meeting_ref,
    )
    moment = parse_instant(at, field="at") if at is not None else None
    stamp = format_instant(moment) if moment is not None else now_iso()
    with store.transaction():
        consult = get_tele_consult(store, consult_id)
        require_transition(
            TRANSITIONS,
            label=f"tele consult {consult_id}",
            current=str(consult["status"]),
            new_status=new_status,
        )
        if new_status == "in_progress":
            latest = latest_consent_statuses(store, consult_id)
            if not consent_gate_satisfied(consult, latest):
                raise InvalidStateError(
                    f"tele consult {consult_id} has no granted treatment consent"
                    + (" and recording consent" if consult["recording_requested"] else "")
                    + "; it cannot start"
                )
            if consult["channel"] != "phone" and not (clean_ref or consult["meeting_ref"]):
                raise ValidationError(
                    f"a {consult['channel']} tele consult needs a meeting ref to start"
                )
        if new_status == "no_show" and stamp < str(consult["starts_at"]):
            raise InvalidStateError(
                f"tele consult {consult_id} starts at {consult['starts_at']};"
                " it cannot be a no-show before then"
            )
        if new_status == "cancelled" and stamp >= str(consult["ends_at"]):
            raise InvalidStateError(
                f"tele consult {consult_id} ended at {consult['ends_at']};"
                " mark it no-show or failed instead of cancelling"
            )
        store.connection.execute(
            "UPDATE tele_consults SET status = ?,"
            " meeting_ref = COALESCE(?, meeting_ref),"
            " started_at = CASE WHEN ? = 'in_progress' THEN ? ELSE started_at END,"
            " ended_at = CASE WHEN ? IN ('completed', 'failed') THEN ? ELSE ended_at END,"
            " outcome = COALESCE(?, outcome),"
            " follow_up_required = CASE WHEN ? = 'completed' THEN ?"
            " ELSE follow_up_required END,"
            " status_reason = COALESCE(?, status_reason) WHERE id = ?",
            (
                new_status,
                clean_ref,
                new_status,
                stamp,
                new_status,
                stamp,
                clean_outcome,
                new_status,
                1 if follow_up_required else 0,
                clean_reason,
                consult_id,
            ),
        )
        audit_status(
            store,
            actor=actor,
            entity="tele_consult",
            entity_id=consult_id,
            current=str(consult["status"]),
            new_status=new_status,
        )
    return get_tele_consult(store, consult_id)
