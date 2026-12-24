"""Timesheet period lifecycle: submit, approve, lock.

Export (approved -> exported) lives with the report it writes in
``pawkeeper.payroll_report``; the transition table here is the one
state machine both sides check, so no verb can invent a shortcut.
Submitting an empty period refuses, and the approver must differ
from both the creator and the submitter, in every mode.
"""

from __future__ import annotations

from typing import Any

from pawkeeper.common import now_iso
from pawkeeper.common_guards import audit_status, require_transition, status_step
from pawkeeper.errors import InvalidStateError
from pawkeeper.payroll import fetch_period
from pawkeeper.store import Store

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
            PERIOD_TRANSITIONS, f"timesheet period {period_id}", str(period["status"]), new_status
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
        audit_status(store, actor, "timesheet_period", period_id, str(period["status"]), new_status)
    return fetch_period(store, period_id)


submit_timesheet = status_step(_move_period, new_status="submitted")
approve_timesheet = status_step(_move_period, new_status="approved")
lock_timesheet = status_step(_move_period, new_status="locked")
