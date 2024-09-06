"""Referral status lifecycle: send, answer, schedule, complete, expire.

Sending has a document checklist: the clinical summary is required at
creation, and urgent/emergency referrals also need an attached
document before they can be sent. A draft held past ``expires_on``
can no longer be sent, and accepting after that date refuses, but an
accepted referral may be scheduled and completed after it.
Segregation of duties: for an internal referral the actor who sent
it cannot accept or decline it; an external referral is exempt,
because the answer arrives from outside and the sending clinic is
the only side that can record it. Scheduling links a real
appointment (same animal, receiving veterinarian or destination
branch, booked/checked-in, starting after the send, serving no other
referral); completion requires an outcome and cannot predate it.
"""

from __future__ import annotations

import json
from typing import Any

from vetora.common import audit_status, now_iso, require_transition
from vetora.errors import ConflictError, InvalidStateError, ValidationError
from vetora.referrals import STATUSES, get_referral
from vetora.scheduling import get_appointment
from vetora.store import Store
from vetora.validation import (
    format_instant,
    optional_text,
    parse_date,
    parse_instant,
    require_actor,
    require_choice,
    utc_today,
)

TRANSITIONS: dict[str, tuple[str, ...]] = {
    "draft": ("sent", "cancelled"),
    "sent": ("accepted", "declined", "cancelled", "expired"),
    "accepted": ("scheduled", "cancelled"),
    "declined": (),
    "scheduled": ("completed", "cancelled"),
    "completed": (),
    "cancelled": (),
    "expired": (),
}
# Which verb-specific inputs each target status takes; anything else
# supplied refuses rather than being silently dropped.
_INPUTS: dict[str, tuple[str, ...]] = {
    "sent": (),
    "accepted": (),
    "declined": ("reason",),
    "scheduled": ("appointment_id",),
    "completed": ("outcome",),
    "cancelled": ("reason",),
}
_REQUIRED_INPUT = {
    "declined": "reason",
    "scheduled": "appointment_id",
    "completed": "outcome",
    "cancelled": "reason",
}


def _check_transition_inputs(
    new_status: str,
    *,
    reason: str | None,
    outcome: str | None,
    appointment_id: int | None,
) -> tuple[str | None, str | None]:
    """Validate the verb-specific inputs as a set; nothing is dropped."""
    supplied = {
        "reason": optional_text(reason, field="reason", max_length=1000),
        "outcome": optional_text(outcome, field="outcome", max_length=2000),
        "appointment_id": appointment_id,
    }
    allowed = _INPUTS[new_status]
    for name, value in supplied.items():
        if value is not None and name not in allowed:
            raise ValidationError(f"{name} does not belong to a referral becoming {new_status}")
    needed = _REQUIRED_INPUT.get(new_status)
    if needed is not None and supplied[needed] is None:
        label = {"reason": "a reason", "outcome": "an outcome", "appointment_id": "an appointment"}[
            needed
        ]
        raise ValidationError(f"a referral becoming {new_status} requires {label}")
    return supplied["reason"], supplied["outcome"]  # type: ignore[return-value]


def transition_referral(
    store: Store,
    *,
    actor: str,
    referral_id: int,
    new_status: str,
    at: str | None = None,
    reason: str | None = None,
    outcome: str | None = None,
    appointment_id: int | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    require_choice(new_status, STATUSES, field="status")
    if new_status in ("draft", "expired"):
        raise ValidationError(f"cannot move a referral to {new_status} directly; expiry is a sweep")
    clean_reason, clean_outcome = _check_transition_inputs(
        new_status, reason=reason, outcome=outcome, appointment_id=appointment_id
    )
    stamp = format_instant(parse_instant(at, field="at")) if at is not None else now_iso()
    with store.transaction():
        referral = get_referral(store, referral_id)
        require_transition(
            TRANSITIONS,
            label=f"referral {referral_id}",
            current=str(referral["status"]),
            new_status=new_status,
        )
        _guard_transition(
            store, referral, new_status, actor=actor, stamp=stamp, appointment_id=appointment_id
        )
        store.connection.execute(
            "UPDATE referrals SET status = ?, updated_at = ?,"
            " sent_at = CASE WHEN ? = 'sent' THEN ? ELSE sent_at END,"
            " sent_by = CASE WHEN ? = 'sent' THEN ? ELSE sent_by END,"
            " responded_at = CASE WHEN ? IN ('accepted', 'declined') THEN ?"
            " ELSE responded_at END,"
            " responded_by = CASE WHEN ? IN ('accepted', 'declined') THEN ?"
            " ELSE responded_by END,"
            " appointment_id = CASE WHEN ? = 'scheduled' THEN ? ELSE appointment_id END,"
            " outcome = CASE WHEN ? = 'completed' THEN ? ELSE outcome END,"
            " decline_reason = CASE WHEN ? = 'declined' THEN ? ELSE decline_reason END,"
            " cancel_reason = CASE WHEN ? = 'cancelled' THEN ? ELSE cancel_reason END"
            " WHERE id = ?",
            (
                new_status,
                stamp,
                new_status,
                stamp,
                new_status,
                actor,
                new_status,
                stamp,
                new_status,
                actor,
                new_status,
                appointment_id,
                new_status,
                clean_outcome,
                new_status,
                clean_reason,
                new_status,
                clean_reason,
                referral_id,
            ),
        )
        _record_status(store, actor, referral_id, str(referral["status"]), new_status)
    return get_referral(store, referral_id)


def _guard_transition(
    store: Store,
    referral: dict[str, Any],
    new_status: str,
    *,
    actor: str,
    stamp: str,
    appointment_id: int | None,
) -> None:
    """The rule each verb carries beyond the state machine itself."""
    if new_status == "sent":
        if stamp[:10] > str(referral["expires_on"]):
            raise InvalidStateError(
                f"referral {referral['id']} expired on {referral['expires_on']}"
                " while still a draft; cancel it and re-refer"
            )
        if referral["urgency"] != "routine" and not referral["document_count"]:
            raise InvalidStateError(
                f"{referral['urgency']} referral {referral['id']} needs at least"
                " one attached document before it can be sent"
            )
    elif new_status in ("accepted", "declined"):
        if stamp < str(referral["sent_at"]):
            raise ValidationError("responded at must not be before the referral was sent")
        if referral["to_branch_id"] is not None and actor == referral["sent_by"]:
            raise InvalidStateError(
                "segregation of duties: the sender cannot answer an internal referral"
            )
        if new_status == "accepted" and stamp[:10] > str(referral["expires_on"]):
            raise InvalidStateError(
                f"referral {referral['id']} expired on {referral['expires_on']};"
                " it can no longer be accepted"
            )
    elif new_status == "scheduled":
        _check_schedule_link(store, referral, int(appointment_id or 0))
    elif new_status == "completed" and stamp < str(referral["appointment_starts_at"]):
        raise ValidationError(
            "completed at must not be before the linked appointment starts"
            f" ({referral['appointment_starts_at']})"
        )


def _check_schedule_link(store: Store, referral: dict[str, Any], appointment_id: int) -> None:
    appointment = get_appointment(store, appointment_id)
    if appointment["animal_id"] != referral["animal_id"]:
        raise ValidationError("appointment is for a different animal than the referral")
    if appointment["status"] not in ("booked", "checked_in"):
        raise InvalidStateError(
            f"appointment {appointment_id} is {appointment['status']}; link a booked one"
        )
    if str(appointment["starts_at"]) <= str(referral["sent_at"]):
        raise ValidationError("the linked appointment must start after the referral was sent")
    if referral["receiving_vet_id"] is not None:
        if appointment["veterinarian_id"] != referral["receiving_vet_id"]:
            raise ValidationError("appointment is not with the referral's receiving veterinarian")
    elif referral["to_branch_id"] is not None and (
        appointment["branch_id"] != referral["to_branch_id"]
    ):
        raise ValidationError(
            f"appointment is at branch {appointment['branch_code']},"
            f" not the destination branch {referral['to_branch_code']}"
        )
    linked = store.connection.execute(
        "SELECT id FROM referrals WHERE appointment_id = ?", (appointment_id,)
    ).fetchone()
    if linked is not None:
        raise ConflictError(f"appointment {appointment_id} already serves referral {linked[0]}")


def _record_status(
    store: Store, actor: str, referral_id: int, current: str, new_status: str
) -> None:
    audit_status(
        store,
        actor=actor,
        entity="referral",
        entity_id=referral_id,
        current=current,
        new_status=new_status,
    )


def expire_referrals(store: Store, *, actor: str, on: str | None = None) -> dict[str, Any]:
    """Sweep sent referrals past their response window into ``expired``.

    Only the awaiting-response state expires: drafts are the sender's
    to cancel, and accepted referrals have had their answer.
    """
    actor = require_actor(actor)
    day = parse_date(on, field="on").isoformat() if on is not None else utc_today().isoformat()
    with store.transaction():
        rows = store.connection.execute(
            "SELECT id FROM referrals WHERE status = 'sent' AND expires_on < ? ORDER BY id",
            (day,),
        ).fetchall()
        ids = [int(row[0]) for row in rows]
        if ids:
            # One batched update plus batched audit inserts, however
            # many referrals the sweep catches; ids travel as one
            # bound JSON array, never interpolated into the SQL.
            stamp = now_iso()
            store.connection.execute(
                "UPDATE referrals SET status = 'expired', updated_at = ?"
                " WHERE status = 'sent'"
                " AND id IN (SELECT value FROM json_each(?))",
                (stamp, json.dumps(ids)),
            )
            store.connection.executemany(
                "INSERT INTO audit_log (actor, action, entity, entity_id, detail, created_at)"
                " VALUES (?, 'status', 'referral', ?, 'sent -> expired', ?)",
                [(actor, referral_id, stamp) for referral_id in ids],
            )
    return {"on": day, "expired": len(ids), "referral_ids": ids}
