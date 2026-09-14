"""Complaint lifecycle steps: assign, acknowledge, investigate,
escalate, respond, close.

Each verb is one guarded transition (see ``TRANSITIONS`` in
``vetora.complaints``) with its stamps and audit entry in a single
transaction; a closed complaint refuses every verb, which is what
immutable means here. Intake and reads live in
``vetora.complaints``, ageing and summaries in
``vetora.complaint_reporting``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from vetora.common import audit_now, mutation
from vetora.common_guards import require_transition
from vetora.complaints import MAX_GOODWILL_CENTS, TRANSITIONS, get_complaint
from vetora.errors import InvalidStateError, ValidationError
from vetora.money import parse_optional_fee_cents
from vetora.registry import require_active_staff
from vetora.results_complaints import Complaint
from vetora.store import Store
from vetora.validation import optional_text, past_instant_or_now, require_text


def assign_complaint(store: Store, *, actor: str, complaint_id: int, assigned_to: int) -> Complaint:
    """Hand an open complaint to an active staff member."""
    with mutation(store, actor) as actor:
        complaint = get_complaint(store, complaint_id)
        if complaint["status"] == "closed":
            raise InvalidStateError(f"complaint {complaint_id} is closed and immutable")
        member = require_active_staff(store, assigned_to)
        store.connection.execute(
            "UPDATE complaints SET assigned_to = ? WHERE id = ?", (assigned_to, complaint_id)
        )
        audit_now(store, actor, "assign", "complaint", complaint_id, member["full_name"])
    return get_complaint(store, complaint_id)


def _stamp(at: str | None, complaint: Complaint, *, field: str) -> str:
    stamp = past_instant_or_now(at, field=field)
    if stamp < complaint["received_at"]:
        raise ValidationError(f"{field} must not be before the complaint was received")
    return stamp


def _move(
    store: Store,
    *,
    actor: str,
    complaint_id: int,
    new_status: str,
    verb: str,
    updates: dict[str, Any] | Callable[[Complaint], dict[str, Any]],
    detail: str | Callable[[Complaint], str],
) -> Complaint:
    """One guarded lifecycle step: transition, stamps, audit, one row.

    An update value or the detail may be a callable of the
    complaint as read inside the transaction, so a stamp derived
    from the current row can never be computed from a stale copy.
    """
    with mutation(store, actor) as actor:
        complaint = get_complaint(store, complaint_id)
        require_transition(
            TRANSITIONS, f"complaint {complaint_id}", complaint["status"], new_status
        )
        raw = updates(complaint) if callable(updates) else updates
        resolved = {
            column: value(complaint) if callable(value) else value for column, value in raw.items()
        }
        columns = ", ".join(f"{column} = ?" for column in resolved)
        store.connection.execute(
            f"UPDATE complaints SET status = ?, {columns} WHERE id = ?",  # noqa: S608
            (new_status, *resolved.values(), complaint_id),
        )
        audit_now(
            store,
            actor,
            verb,
            "complaint",
            complaint_id,
            detail(complaint) if callable(detail) else detail,
        )
    return get_complaint(store, complaint_id)


def acknowledge_complaint(
    store: Store, *, actor: str, complaint_id: int, at: str | None = None
) -> Complaint:
    """Tell the client the complaint is in hand, stamping when."""
    return _move(
        store,
        actor=actor,
        complaint_id=complaint_id,
        new_status="acknowledged",
        verb="acknowledge",
        updates={"acknowledged_at": lambda c: _stamp(at, c, field="acknowledged at")},
        detail="acknowledged",
    )


def investigate_complaint(
    store: Store, *, actor: str, complaint_id: int, at: str | None = None
) -> Complaint:
    """Start investigating; acknowledgement is stamped if missing."""
    return _move(
        store,
        actor=actor,
        complaint_id=complaint_id,
        new_status="investigating",
        verb="investigate",
        updates={
            "acknowledged_at": lambda c: c["acknowledged_at"]
            or _stamp(at, c, field="acknowledged at")
        },
        detail=lambda c: c["status"],
    )


def escalate_complaint(
    store: Store,
    *,
    actor: str,
    complaint_id: int,
    reason: str | None = None,
    at: str | None = None,
) -> Complaint:
    """Escalate an open complaint; the reason rides the audit entry."""
    clean_reason = optional_text(reason, field="escalation reason", max_length=500)
    return _move(
        store,
        actor=actor,
        complaint_id=complaint_id,
        new_status="escalated",
        verb="escalate",
        updates={"escalated_at": lambda c: _stamp(at, c, field="escalated at")},
        detail=clean_reason or (lambda c: c["status"]),
    )


def respond_complaint(
    store: Store,
    *,
    actor: str,
    complaint_id: int,
    resolution: str,
    at: str | None = None,
) -> Complaint:
    """Send the substantive response, recording its resolution."""
    clean_resolution = require_text(resolution, field="resolution", max_length=2000)

    def updates(complaint: Complaint) -> dict[str, Any]:
        stamp = _stamp(at, complaint, field="responded at")
        return {
            "responded_at": stamp,
            "resolution": clean_resolution,
            "acknowledged_at": complaint["acknowledged_at"] or stamp,
        }

    return _move(
        store,
        actor=actor,
        complaint_id=complaint_id,
        new_status="responded",
        verb="respond",
        updates=updates,
        detail=clean_resolution[:120],
    )


def close_complaint(
    store: Store, *, actor: str, complaint_id: int, goodwill: str | None = None
) -> Complaint:
    """Close a responded complaint, agreeing any goodwill gesture."""
    cents = parse_optional_fee_cents(goodwill, field="goodwill", maximum_cents=MAX_GOODWILL_CENTS)
    return _move(
        store,
        actor=actor,
        complaint_id=complaint_id,
        new_status="closed",
        verb="close",
        updates={"goodwill_cents": cents},
        detail=f"goodwill {goodwill}" if goodwill else "no goodwill",
    )
