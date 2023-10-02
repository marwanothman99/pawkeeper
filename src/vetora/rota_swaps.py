"""Shift swaps: two published shifts exchange people, with approval.

A swap is an exchange, not a giveaway: the requester's shift and the
counterpart's shift trade staff members, so cover at both branches is
preserved. Both shifts must be published (a draft is simply edited),
of the same role, and held by different people. The state machine is

    pending_counterpart -> pending_manager -> approved
                         \\-> rejected (counterpart declines, or the
                              manager refuses at the second step)

and the requester may cancel while either step is pending. Approval
re-validates everything that could have changed since the request:
both shifts still published and still held by the named people, the
working-time rules for each person taking the other's shift, and no
booked appointments stranded at a rota-enforced branch. The exchange
itself is one transaction, so the rota never shows a half-swap.
"""

from __future__ import annotations

from typing import Any

from vetora.common import now_iso, row_dict
from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from vetora.rota import validate_assignment
from vetora.rota_shifts import get_shift, refuse_orphaning_appointments
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_instant,
    require_actor,
    require_choice,
    require_positive_id,
)

SWAP_STATUSES = (
    "pending_counterpart",
    "pending_manager",
    "approved",
    "rejected",
    "cancelled",
)
_PENDING = ("pending_counterpart", "pending_manager")

_SELECT = (
    "SELECT sw.id, sw.shift_id, sw.counterpart_shift_id,"
    " sw.requested_by_staff_id, rs.full_name AS requested_by_name,"
    " sw.counterpart_staff_id, cs.full_name AS counterpart_name,"
    " a.code AS branch_code, ash.starts_at, ash.ends_at,"
    " b.code AS counterpart_branch_code,"
    " bsh.starts_at AS counterpart_starts_at, bsh.ends_at AS counterpart_ends_at,"
    " sw.status, sw.reason, sw.decided_by, sw.created_at, sw.updated_at"
    " FROM shift_swaps sw"
    " JOIN staff rs ON rs.id = sw.requested_by_staff_id"
    " JOIN staff cs ON cs.id = sw.counterpart_staff_id"
    " JOIN shifts ash ON ash.id = sw.shift_id"
    " JOIN branches a ON a.id = ash.branch_id"
    " JOIN shifts bsh ON bsh.id = sw.counterpart_shift_id"
    " JOIN branches b ON b.id = bsh.branch_id"
)


def request_swap(
    store: Store,
    *,
    actor: str,
    shift_id: int,
    counterpart_shift_id: int,
    reason: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    clean_reason = optional_text(reason, field="reason", max_length=300)
    if shift_id == counterpart_shift_id:
        raise ValidationError("a shift cannot be swapped with itself")
    with store.transaction():
        shift = get_shift(store, shift_id)
        counterpart = get_shift(store, counterpart_shift_id)
        for candidate in (shift, counterpart):
            if candidate["status"] != "published":
                raise InvalidStateError(
                    f"shift {candidate['id']} is {candidate['status']};"
                    " only published shifts swap - edit a draft instead"
                )
        if shift["staff_id"] == counterpart["staff_id"]:
            raise ValidationError("both shifts belong to the same staff member")
        if shift["role_on_shift"] != counterpart["role_on_shift"]:
            raise ValidationError(
                f"a {shift['role_on_shift']} shift cannot swap with a"
                f" {counterpart['role_on_shift']} shift"
            )
        pending = store.connection.execute(
            "SELECT id FROM shift_swaps WHERE status IN"
            " ('pending_counterpart', 'pending_manager')"
            " AND (shift_id IN (?, ?) OR counterpart_shift_id IN (?, ?))"
            " ORDER BY id LIMIT 1",
            (shift_id, counterpart_shift_id, shift_id, counterpart_shift_id),
        ).fetchone()
        if pending is not None:
            raise ConflictError(f"swap {pending[0]} is already pending for one of these shifts")
        cursor = store.connection.execute(
            "INSERT INTO shift_swaps (shift_id, counterpart_shift_id,"
            " requested_by_staff_id, counterpart_staff_id, status, reason,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, 'pending_counterpart', ?, ?, ?)",
            (
                shift_id,
                counterpart_shift_id,
                shift["staff_id"],
                counterpart["staff_id"],
                clean_reason,
                now_iso(),
                now_iso(),
            ),
        )
        swap_id = int(cursor.lastrowid or 0)
        store.audit(actor, "request", "shift_swap", swap_id, clean_reason or "", now_iso())
    return get_swap(store, swap_id)


def get_swap(store: Store, swap_id: int) -> dict[str, Any]:
    require_positive_id(swap_id, field="swap id")
    row = store.connection.execute(_SELECT + " WHERE sw.id = ?", (swap_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"shift swap {swap_id} does not exist")
    return row_dict(row)


def list_swaps(
    store: Store, *, status: str | None = None, staff_id: int | None = None
) -> list[dict[str, Any]]:
    require_choice(status, SWAP_STATUSES, field="status")
    if staff_id is not None:
        require_positive_id(staff_id, field="staff id")
    rows = store.connection.execute(
        _SELECT + " WHERE (? IS NULL OR sw.status = ?)"
        " AND (? IS NULL OR sw.requested_by_staff_id = ? OR sw.counterpart_staff_id = ?)"
        " ORDER BY sw.id DESC",
        (status, status, staff_id, staff_id, staff_id),
    ).fetchall()
    return [row_dict(row) for row in rows]


def _set_status(store: Store, actor: str, swap_id: int, status: str, action: str) -> None:
    store.connection.execute(
        "UPDATE shift_swaps SET status = ?, decided_by = ?, updated_at = ? WHERE id = ?",
        (status, actor, now_iso(), swap_id),
    )
    store.audit(actor, action, "shift_swap", swap_id, status, now_iso())


def respond_swap(
    store: Store, *, actor: str, swap_id: int, staff_id: int, accept: bool
) -> dict[str, Any]:
    """The counterpart accepts (to manager review) or declines (final)."""
    actor = require_actor(actor)
    with store.transaction():
        swap = get_swap(store, swap_id)
        if swap["status"] != "pending_counterpart":
            raise InvalidStateError(
                f"swap {swap_id} is {swap['status']}; it is not awaiting the counterpart"
            )
        if staff_id != swap["counterpart_staff_id"]:
            raise ValidationError(
                f"only counterpart staff member {swap['counterpart_staff_id']}"
                " can respond to this swap"
            )
        _set_status(
            store,
            actor,
            swap_id,
            "pending_manager" if accept else "rejected",
            "accept" if accept else "decline",
        )
    return get_swap(store, swap_id)


def cancel_swap(store: Store, *, actor: str, swap_id: int, staff_id: int) -> dict[str, Any]:
    actor = require_actor(actor)
    with store.transaction():
        swap = get_swap(store, swap_id)
        if swap["status"] not in _PENDING:
            raise InvalidStateError(f"swap {swap_id} is {swap['status']} and final")
        if staff_id != swap["requested_by_staff_id"]:
            raise ValidationError("only the requester can cancel this swap")
        _set_status(store, actor, swap_id, "cancelled", "cancel")
    return get_swap(store, swap_id)


def decide_swap(store: Store, *, actor: str, swap_id: int, approve: bool) -> dict[str, Any]:
    """Manager decision; approval re-validates and exchanges atomically."""
    actor = require_actor(actor)
    with store.transaction():
        swap = get_swap(store, swap_id)
        if swap["status"] != "pending_manager":
            raise InvalidStateError(
                f"swap {swap_id} is {swap['status']}; it is not awaiting a manager"
            )
        if not approve:
            _set_status(store, actor, swap_id, "rejected", "reject")
            return get_swap(store, swap_id)
        shift = get_shift(store, int(swap["shift_id"]))
        counterpart = get_shift(store, int(swap["counterpart_shift_id"]))
        _revalidate(store, swap, shift, counterpart)
        store.connection.execute(
            "UPDATE shifts SET staff_id = ? WHERE id = ?",
            (swap["counterpart_staff_id"], shift["id"]),
        )
        store.connection.execute(
            "UPDATE shifts SET staff_id = ? WHERE id = ?",
            (swap["requested_by_staff_id"], counterpart["id"]),
        )
        _set_status(store, actor, swap_id, "approved", "approve")
    return get_swap(store, swap_id)


def _revalidate(
    store: Store,
    swap: dict[str, Any],
    shift: dict[str, Any],
    counterpart: dict[str, Any],
) -> None:
    for candidate, expected in (
        (shift, swap["requested_by_staff_id"]),
        (counterpart, swap["counterpart_staff_id"]),
    ):
        if candidate["status"] != "published":
            raise InvalidStateError(
                f"shift {candidate['id']} is {candidate['status']}; the swap cannot proceed"
            )
        if candidate["staff_id"] != expected:
            raise InvalidStateError(
                f"shift {candidate['id']} has changed hands since the swap was requested"
            )
        refuse_orphaning_appointments(store, candidate)
    excluded = (int(shift["id"]), int(counterpart["id"]))
    validate_assignment(
        store,
        staff_id=int(swap["counterpart_staff_id"]),
        start=parse_instant(str(shift["starts_at"]), field="starts at"),
        end=parse_instant(str(shift["ends_at"]), field="ends at"),
        exclude_shift_ids=excluded,
    )
    validate_assignment(
        store,
        staff_id=int(swap["requested_by_staff_id"]),
        start=parse_instant(str(counterpart["starts_at"]), field="starts at"),
        end=parse_instant(str(counterpart["ends_at"]), field="ends at"),
        exclude_shift_ids=excluded,
    )
