"""Staff rotas: weekly shift plans per branch, with working-time rules.

A rota week is one branch's plan for one ISO week (Monday to Sunday,
UTC). Shifts are added to a draft week as ``planned``; publishing the
week turns them ``published`` and locks them - a published shift can
only be cancelled (with a reason) or, once it has ended, completed.
Adding a shift to an already-published week creates it ``published``
immediately, which is how sickness cover is recorded; it is never
silently left as a draft nobody can see.

A shift's branch need not be the staff member's home branch: covering
another site is the point of a rota. The role on shift is a snapshot of
the staff member's registered role and must equal it, so a nurse can
never be rostered as the veterinarian. Three working-time rules are
refusals, not warnings, because a rota that breaks them is not a plan
anyone can lawfully work:

- no two shifts for one person overlap (half-open, like appointments);
- at least ``MIN_REST_HOURS`` between one shift ending and the next
  starting, in either direction;
- at most ``MAX_SHIFT_MINUTES`` per shift and ``MAX_WEEKLY_MINUTES``
  per ISO week, with a shift crossing midnight on Sunday split by
  overlap between the two weeks it touches.

Cancelled shifts free the person completely. Planned, published and
completed shifts all count: a completed shift really was worked, so it
still bounds rest and weekly hours around it.

Enforcement is opt-in per branch (``branches.rota_enforced``, default
off, so existing databases keep booking exactly as before). When a
branch enforces its rota, ``require_rota_coverage`` is the booking
rule: the veterinarian needs a published (or completed) shift at that
branch covering the whole appointment, and that shift - not the home
branch - is what authorises a visiting veterinarian there.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import now_iso, row_dict
from vetora.errors import ConflictError, InvalidStateError, NotFoundError
from vetora.store import Store
from vetora.validation import (
    format_instant,
    parse_date,
    parse_instant,
    require_actor,
    require_choice,
)

SHIFT_STATUSES = ("planned", "published", "cancelled", "completed")
WEEK_STATUSES = ("draft", "published")
COUNTING_STATUSES = ("planned", "published", "completed")
MIN_REST_HOURS = 11
MIN_SHIFT_MINUTES = 15
MAX_SHIFT_MINUTES = 16 * 60
MAX_WEEKLY_MINUTES = 48 * 60
OVERTIME_WEEKLY_MINUTES = 40 * 60

_WEEK_SELECT = (
    "SELECT w.id, w.branch_id, b.code AS branch_code, w.week_start, w.status,"
    " w.created_by, w.created_at, w.published_by, w.published_at,"
    " (SELECT COUNT(*) FROM shifts sh WHERE sh.rota_week_id = w.id"
    "   AND sh.status != 'cancelled') AS shifts"
    " FROM rota_weeks w JOIN branches b ON b.id = w.branch_id"
)


def week_start_for(day: date) -> date:
    """The Monday of the ISO week containing ``day``."""
    return day - timedelta(days=day.weekday())


def _week_bounds(moment: datetime) -> tuple[datetime, datetime]:
    monday = week_start_for(moment.date())
    start = datetime.combine(monday, time.min, tzinfo=timezone.utc)
    return start, start + timedelta(days=7)


def _overlap_minutes(start: datetime, end: datetime, lo: datetime, hi: datetime) -> int:
    clipped = min(end, hi) - max(start, lo)
    return max(0, int(clipped.total_seconds() // 60))


def validate_assignment(
    store: Store,
    *,
    staff_id: int,
    start: datetime,
    end: datetime,
    exclude_shift_ids: tuple[int, ...] = (),
) -> None:
    """Refuse an assignment that overlaps, breaks rest, or busts the week.

    One bounded query fetches the person's counting shifts around the
    candidate (rest window and touched weeks); the arithmetic is over
    that person's shifts only, never the whole table.
    """
    week_lo, _ = _week_bounds(start)
    _, week_hi = _week_bounds(end - timedelta(minutes=1))
    rest = timedelta(hours=MIN_REST_HOURS)
    rows = store.connection.execute(
        "SELECT id, starts_at, ends_at FROM shifts"
        " WHERE staff_id = ? AND status IN ('planned', 'published', 'completed')"
        " AND starts_at < ? AND ends_at > ? ORDER BY starts_at, id",
        (
            staff_id,
            format_instant(max(end + rest, week_hi)),
            format_instant(min(start - rest, week_lo)),
        ),
    ).fetchall()
    weekly: dict[datetime, int] = {}
    cursor = week_lo
    while cursor < week_hi:
        weekly[cursor] = _overlap_minutes(start, end, cursor, cursor + timedelta(days=7))
        cursor += timedelta(days=7)
    for row in rows:
        if int(row["id"]) in exclude_shift_ids:
            continue
        other_start = parse_instant(str(row["starts_at"]), field="starts at")
        other_end = parse_instant(str(row["ends_at"]), field="ends at")
        if other_start < end and start < other_end:
            raise ConflictError(
                f"staff member {staff_id} already has shift {row['id']}"
                f" from {row['starts_at']} to {row['ends_at']}"
            )
        gap = start - other_end if other_end <= start else other_start - end
        if gap < rest:
            raise ConflictError(
                f"shift would leave {int(gap.total_seconds() // 60)} minutes of rest"
                f" next to shift {row['id']}; at least {MIN_REST_HOURS} hours is required"
            )
        for monday in weekly:
            weekly[monday] += _overlap_minutes(
                other_start, other_end, monday, monday + timedelta(days=7)
            )
    for monday, minutes in weekly.items():
        if minutes > MAX_WEEKLY_MINUTES:
            raise ConflictError(
                f"staff member {staff_id} would work {minutes} minutes in the week"
                f" of {monday.date().isoformat()}; the cap is {MAX_WEEKLY_MINUTES}"
            )


def week_row(store: Store, branch_id: int, monday: date) -> dict[str, Any] | None:
    row = store.connection.execute(
        _WEEK_SELECT + " WHERE w.branch_id = ? AND w.week_start = ?",
        (branch_id, monday.isoformat()),
    ).fetchone()
    return row_dict(row) if row is not None else None


def ensure_week(store: Store, actor: str, branch_id: int, start: datetime) -> dict[str, Any]:
    monday = week_start_for(start.date())
    week = week_row(store, branch_id, monday)
    if week is not None:
        return week
    cursor = store.connection.execute(
        "INSERT INTO rota_weeks (branch_id, week_start, status, created_by, created_at)"
        " VALUES (?, ?, 'draft', ?, ?)",
        (branch_id, monday.isoformat(), actor, now_iso()),
    )
    week_id = int(cursor.lastrowid or 0)
    store.audit(actor, "create", "rota_week", week_id, monday.isoformat(), now_iso())
    created = week_row(store, branch_id, monday)
    if created is None:  # pragma: no cover - just inserted in this transaction
        raise NotFoundError("rota week vanished during creation")
    return created


def publish_week(
    store: Store, *, actor: str, branch: str | int | None, week_start: str
) -> dict[str, Any]:
    """Publish one branch's draft week, locking its planned shifts."""
    actor = require_actor(actor)
    monday = week_start_for(parse_date(week_start, field="week start"))
    with store.transaction():
        site = resolve_branch(store, branch, require_active=True)
        week = week_row(store, int(site["id"]), monday)
        if week is None:
            raise NotFoundError(f"branch {site['code']} has no rota week of {monday.isoformat()}")
        if week["status"] == "published":
            raise InvalidStateError(
                f"rota week of {monday.isoformat()} at {site['code']} is already published"
            )
        cursor = store.connection.execute(
            "UPDATE shifts SET status = 'published'"
            " WHERE rota_week_id = ? AND status = 'planned'",
            (week["id"],),
        )
        if cursor.rowcount == 0:
            raise InvalidStateError(
                f"rota week of {monday.isoformat()} at {site['code']} has no"
                " planned shifts to publish"
            )
        store.connection.execute(
            "UPDATE rota_weeks SET status = 'published', published_by = ?,"
            " published_at = ? WHERE id = ?",
            (actor, now_iso(), week["id"]),
        )
        store.audit(
            actor,
            "publish",
            "rota_week",
            int(week["id"]),
            f"{cursor.rowcount} shift(s)",
            now_iso(),
        )
        published = cursor.rowcount
    result = week_row(store, int(site["id"]), monday)
    if result is None:  # pragma: no cover - published in this transaction
        raise NotFoundError("rota week vanished during publishing")
    result["shifts_published"] = published
    return result


def list_weeks(
    store: Store, *, branch: str | int | None = None, status: str | None = None
) -> list[dict[str, Any]]:
    require_choice(status, WEEK_STATUSES, field="status")
    branch_id = branch_filter_id(store, branch)
    rows = store.connection.execute(
        _WEEK_SELECT + " WHERE (? IS NULL OR w.branch_id = ?) AND (? IS NULL OR w.status = ?)"
        " ORDER BY w.week_start, b.code, w.id",
        (branch_id, branch_id, status, status),
    ).fetchall()
    return [row_dict(row) for row in rows]


def set_rota_enforcement(
    store: Store, *, actor: str, branch: str | int | None, enabled: bool
) -> dict[str, Any]:
    """Switch appointment-vs-rota enforcement for one branch on or off."""
    actor = require_actor(actor)
    with store.transaction():
        site = resolve_branch(store, branch, require_active=enabled)
        if bool(site["rota_enforced"]) == enabled:
            state = "on" if enabled else "off"
            raise InvalidStateError(f"rota enforcement at branch {site['code']} is already {state}")
        store.connection.execute(
            "UPDATE branches SET rota_enforced = ? WHERE id = ?",
            (1 if enabled else 0, site["id"]),
        )
        store.audit(
            actor,
            "rota_enforcement",
            "branch",
            int(site["id"]),
            "on" if enabled else "off",
            now_iso(),
        )
    return resolve_branch(store, int(site["id"]))


def require_rota_coverage(
    store: Store,
    *,
    staff_id: int,
    branch_id: int,
    start: datetime,
    end: datetime,
    role: str = "veterinarian",
) -> bool:
    """Enforce the rota for one booking; returns whether it was enforced.

    Off (the default) means the caller applies the home-branch rule.
    On means a published or completed shift in ``role`` at this branch
    must cover the whole window, whoever's home branch it is. Surgery
    checks its surgeon and its anaesthetist (vet or nurse) this way.
    """
    branch = resolve_branch(store, branch_id)
    if not branch["rota_enforced"]:
        return False
    row = store.connection.execute(
        "SELECT id FROM shifts WHERE staff_id = ? AND branch_id = ?"
        " AND role_on_shift = ?"
        " AND status IN ('published', 'completed')"
        " AND starts_at <= ? AND ends_at >= ? ORDER BY starts_at, id LIMIT 1",
        (staff_id, branch_id, role, format_instant(start), format_instant(end)),
    ).fetchone()
    if row is None:
        raise ConflictError(
            f"branch {branch['code']} enforces its rota and {role}"
            f" {staff_id} has no published shift there covering"
            f" {format_instant(start)} to {format_instant(end)}"
        )
    return True
