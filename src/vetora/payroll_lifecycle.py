"""Timesheet period lifecycle: submit, approve, lock.

Export (approved -> exported) lives with the report it writes in
``vetora.payroll_report``; the transition table here is the one
state machine both sides check, so no verb can invent a shortcut.
Submitting an empty period refuses, and the approver must differ
from both the creator and the submitter, in every mode.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from vetora.common import audit_status, now_iso, require_transition
from vetora.errors import InvalidStateError
from vetora.payroll import fetch_period
from vetora.store import Store
from vetora.validation import require_actor

PERIOD_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "open": ("submitted",),
    "submitted": ("approved",),
    "approved": ("exported",),
    "exported": ("locked",),
    "locked": (),
}
_STAMP_SQL = {
    "submitted": "UPDATE timesheet_periods SET status = ?, submitted_by = ?,"
    " submitted_at = ? WHERE id = ?",
    "approved": "UPDATE timesheet_periods SET status = ?, approved_by = ?,"
    " approved_at = ? WHERE id = ?",
}


def _move_period(store: Store, *, actor: str, period_id: int, new_status: str) -> dict[str, Any]:
    with store.transaction():
        period = fetch_period(store, period_id)
        require_transition(
            PERIOD_TRANSITIONS,
            label=f"timesheet period {period_id}",
            current=str(period["status"]),
            new_status=new_status,
        )
        if new_status == "submitted" and int(period["entry_count"]) == 0:
            raise InvalidStateError(
                f"timesheet period {period_id} has no entries;"
                " generate or add entries before submitting"
            )
        if new_status == "approved" and actor in (
            period["created_by"],
            period["submitted_by"],
        ):
            raise InvalidStateError(
                "the approver must differ from the creator and the submitter"
                f" (created by {period['created_by']},"
                f" submitted by {period['submitted_by']})"
            )
        stamp = _STAMP_SQL.get(new_status)
        if stamp is not None:
            store.connection.execute(stamp, (new_status, actor, now_iso(), period_id))
        else:
            store.connection.execute(
                "UPDATE timesheet_periods SET status = ? WHERE id = ?",
                (new_status, period_id),
            )
        audit_status(
            store,
            actor=actor,
            entity="timesheet_period",
            entity_id=period_id,
            current=str(period["status"]),
            new_status=new_status,
        )
    return fetch_period(store, period_id)


def _period_step(new_status: str) -> Callable[..., dict[str, Any]]:
    """A submit/approve/lock verb: one guarded move, actor required."""

    def step(store: Store, *, actor: str, period_id: int) -> dict[str, Any]:
        return _move_period(
            store, actor=require_actor(actor), period_id=period_id, new_status=new_status
        )

    return step


submit_timesheet = _period_step("submitted")
approve_timesheet = _period_step("approved")
lock_timesheet = _period_step("locked")
