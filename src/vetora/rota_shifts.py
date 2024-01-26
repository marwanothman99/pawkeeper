"""Shift lifecycle: planning, moving, cancelling and completing shifts.

The working-time rules (overlap, rest, weekly cap) live here with the
assignment they guard; rota weeks, publishing and branch enforcement
live in ``vetora.rota``.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from typing import Any

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import now_iso, row_dict
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.registry import STAFF_ROLES, get_staff
from vetora.rota import (
    MAX_SHIFT_MINUTES,
    MIN_SHIFT_MINUTES,
    SHIFT_STATUSES,
    ensure_week,
    validate_assignment,
)
from vetora.store import Store
from vetora.validation import (
    format_instant,
    parse_date,
    parse_instant,
    require_actor,
    require_choice,
    require_positive_id,
    require_text,
)

SHIFT_SELECT = (
    "SELECT sh.id, sh.rota_week_id, sh.branch_id, b.code AS branch_code,"
    " sh.staff_id, s.full_name AS staff_name, s.branch_id AS home_branch_id,"
    " hb.code AS home_branch_code, sh.role_on_shift, sh.starts_at, sh.ends_at,"
    " sh.status, sh.cancel_reason, sh.created_by, sh.created_at"
    " FROM shifts sh JOIN branches b ON b.id = sh.branch_id"
    " JOIN staff s ON s.id = sh.staff_id JOIN branches hb ON hb.id = s.branch_id"
)


def _clean_shift_times(starts_at: str, ends_at: str) -> tuple[datetime, datetime]:
    start = parse_instant(starts_at, field="starts at")
    end = parse_instant(ends_at, field="ends at")
    minutes = int((end - start).total_seconds() // 60)
    if end <= start:
        raise ValidationError("ends at must be after starts at")
    if not MIN_SHIFT_MINUTES <= minutes <= MAX_SHIFT_MINUTES:
        raise ValidationError(
            f"a shift must be between {MIN_SHIFT_MINUTES} and {MAX_SHIFT_MINUTES} minutes"
        )
    return start, end


def create_shift(
    store: Store,
    *,
    actor: str,
    staff_id: int,
    starts_at: str,
    ends_at: str,
    branch: str | int | None = None,
    role_on_shift: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    start, end = _clean_shift_times(starts_at, ends_at)
    require_choice(role_on_shift, STAFF_ROLES, field="role on shift")
    with store.transaction():
        member = get_staff(store, staff_id)
        if not member["active"]:
            raise InvalidStateError(f"staff member {staff_id} is inactive")
        role = role_on_shift or str(member["role"])
        if role != member["role"]:
            raise ValidationError(
                f"staff member {staff_id} is a {member['role']} and cannot be"
                f" rostered as a {role}"
            )
        site = resolve_branch(store, branch, require_active=True)
        validate_assignment(store, staff_id=staff_id, start=start, end=end)
        week = ensure_week(store, actor, int(site["id"]), start)
        status = "published" if week["status"] == "published" else "planned"
        cursor = store.connection.execute(
            "INSERT INTO shifts (rota_week_id, branch_id, staff_id, role_on_shift,"
            " starts_at, ends_at, status, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                week["id"],
                site["id"],
                staff_id,
                role,
                format_instant(start),
                format_instant(end),
                status,
                actor,
                now_iso(),
            ),
        )
        shift_id = int(cursor.lastrowid or 0)
        store.audit(actor, "create", "shift", shift_id, f"{site['code']} {status}", now_iso())
    return get_shift(store, shift_id)


def get_shift(store: Store, shift_id: int) -> dict[str, Any]:
    require_positive_id(shift_id, field="shift id")
    row = store.connection.execute(SHIFT_SELECT + " WHERE sh.id = ?", (shift_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"shift {shift_id} does not exist")
    return row_dict(row)


def list_shifts(
    store: Store,
    *,
    branch: str | int | None = None,
    staff_id: int | None = None,
    status: str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    limit: int = 500,
) -> list[dict[str, Any]]:
    require_choice(status, SHIFT_STATUSES, field="status")
    if limit <= 0:
        raise ValidationError("limit must be positive")
    if staff_id is not None:
        require_positive_id(staff_id, field="staff id")
    branch_id = branch_filter_id(store, branch)
    lo = (
        format_instant(
            datetime.combine(
                parse_date(from_date, field="from date"), time.min, tzinfo=timezone.utc
            )
        )
        if from_date
        else None
    )
    hi = None
    if to_date:
        day = parse_date(to_date, field="to date") + timedelta(days=1)
        hi = format_instant(datetime.combine(day, time.min, tzinfo=timezone.utc))
    if lo and hi and hi <= lo:
        raise ValidationError("to date must not be before from date")
    rows = store.connection.execute(
        SHIFT_SELECT + " WHERE (? IS NULL OR sh.branch_id = ?) AND (? IS NULL OR sh.staff_id = ?)"
        " AND (? IS NULL OR sh.status = ?) AND (? IS NULL OR sh.starts_at >= ?)"
        " AND (? IS NULL OR sh.starts_at < ?) ORDER BY sh.starts_at, sh.id LIMIT ?",
        (branch_id, branch_id, staff_id, staff_id, status, status, lo, lo, hi, hi, limit),
    ).fetchall()
    return [row_dict(row) for row in rows]


def update_shift(
    store: Store, *, actor: str, shift_id: int, starts_at: str, ends_at: str
) -> dict[str, Any]:
    """Move a planned shift; published shifts are locked (cancel instead)."""
    actor = require_actor(actor)
    start, end = _clean_shift_times(starts_at, ends_at)
    with store.transaction():
        shift = get_shift(store, shift_id)
        if shift["status"] != "planned":
            raise InvalidStateError(
                f"shift {shift_id} is {shift['status']}; only planned shifts can move,"
                " cancel a published shift with a reason instead"
            )
        validate_assignment(
            store,
            staff_id=int(shift["staff_id"]),
            start=start,
            end=end,
            exclude_shift_ids=(shift_id,),
        )
        week = ensure_week(store, actor, int(shift["branch_id"]), start)
        if week["status"] == "published" and int(week["id"]) != int(shift["rota_week_id"]):
            raise InvalidStateError(
                "the target week is already published; add the shift there"
                " directly instead of moving a draft into it"
            )
        store.connection.execute(
            "UPDATE shifts SET rota_week_id = ?, starts_at = ?, ends_at = ? WHERE id = ?",
            (week["id"], format_instant(start), format_instant(end), shift_id),
        )
        store.audit(actor, "update", "shift", shift_id, format_instant(start), now_iso())
    return get_shift(store, shift_id)


def cancel_shift(store: Store, *, actor: str, shift_id: int, reason: str) -> dict[str, Any]:
    actor = require_actor(actor)
    clean_reason = require_text(reason, field="cancel reason", max_length=300)
    with store.transaction():
        shift = get_shift(store, shift_id)
        if shift["status"] not in ("planned", "published"):
            raise InvalidStateError(f"shift {shift_id} is {shift['status']} and final")
        if shift["status"] == "published":
            refuse_orphaning_appointments(store, shift)
        store.connection.execute(
            "UPDATE shifts SET status = 'cancelled', cancel_reason = ? WHERE id = ?",
            (clean_reason, shift_id),
        )
        # A pending swap over a cancelled shift can never complete.
        store.connection.execute(
            "UPDATE shift_swaps SET status = 'cancelled', updated_at = ?"
            " WHERE status IN ('pending_counterpart', 'pending_manager')"
            " AND (shift_id = ? OR counterpart_shift_id = ?)",
            (now_iso(), shift_id, shift_id),
        )
        store.audit(actor, "cancel", "shift", shift_id, clean_reason, now_iso())
    return get_shift(store, shift_id)


def refuse_orphaning_appointments(store: Store, shift: dict[str, Any]) -> None:
    """Cancelling cover under booked work would strand it.

    Appointments and surgery cases (surgeon or anaesthetist) booked
    against this shift at a rota-enforced branch both count.
    """
    branch = resolve_branch(store, int(shift["branch_id"]))
    if not branch["rota_enforced"]:
        return
    row = store.connection.execute(
        "SELECT"
        " (SELECT COUNT(*) FROM appointments ap JOIN rooms r ON r.id = ap.room_id"
        "   WHERE ap.veterinarian_id = ? AND r.branch_id = ?"
        "   AND ap.status IN ('booked', 'checked_in')"
        "   AND ap.starts_at >= ? AND ap.ends_at <= ?) AS appointments,"
        " (SELECT COUNT(*) FROM surgery_cases c JOIN rooms r"
        "   ON r.id = c.theatre_room_id"
        "   WHERE (c.surgeon_id = ? OR c.anaesthetist_id = ?) AND r.branch_id = ?"
        "   AND c.status IN ('scheduled', 'admitted', 'anaesthetised',"
        "                    'in_progress', 'recovery')"
        "   AND c.starts_at >= ? AND c.ends_at <= ?) AS surgery_cases",
        (
            shift["staff_id"],
            shift["branch_id"],
            shift["starts_at"],
            shift["ends_at"],
            shift["staff_id"],
            shift["staff_id"],
            shift["branch_id"],
            shift["starts_at"],
            shift["ends_at"],
        ),
    ).fetchone()
    if int(row["appointments"]) or int(row["surgery_cases"]):
        raise InvalidStateError(
            f"shift {shift['id']} covers {row['appointments']} booked appointment(s)"
            f" and {row['surgery_cases']} surgery case(s) at branch"
            f" {shift['branch_code']}; move or cancel them before cancelling the shift"
        )


def complete_shift(store: Store, *, actor: str, shift_id: int) -> dict[str, Any]:
    actor = require_actor(actor)
    with store.transaction():
        shift = get_shift(store, shift_id)
        if shift["status"] != "published":
            raise InvalidStateError(
                f"shift {shift_id} is {shift['status']}; only published shifts complete"
            )
        if str(shift["ends_at"]) > now_iso():
            raise InvalidStateError(f"shift {shift_id} has not ended yet")
        store.connection.execute("UPDATE shifts SET status = 'completed' WHERE id = ?", (shift_id,))
        store.audit(actor, "complete", "shift", shift_id, "", now_iso())
    return get_shift(store, shift_id)
