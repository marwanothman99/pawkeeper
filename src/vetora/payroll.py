"""Staff hours: timesheet periods and effective-dated pay rates.

A period is one branch's pay window (at most a year, never overlapping
another period at the same branch, whatever its status - two windows
claiming the same day would pay it twice). It moves open -> submitted
-> approved -> exported -> locked; entries are edited only while open
(``vetora.payroll_entries``), the approver must differ from both the
creator and the submitter, and locking is only possible after export,
so the exported file always matches a frozen record.

Pay rates are hourly cents effective from a date. The rate in force
on a work date is the latest row effective on or before it; setting a
rate for a date that already has one replaces it (a correction, still
audited), because the alternative - two rates for one day - is not a
thing payroll can mean. A staff member with entries but no rate in
force is reported as missing, never silently paid zero: export
refuses until a rate exists (``vetora.payroll_report``).
"""

from __future__ import annotations

from typing import Any

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import (
    audit_now,
    fetch_dict,
    fetch_dicts,
    insert_row,
    mutation,
    now_iso,
)
from vetora.errors import ConflictError, InvalidStateError, ValidationError
from vetora.money import add_formatted_cents, parse_cents
from vetora.registry import get_staff
from vetora.store import Store
from vetora.validation import (
    parse_date,
    require_actor,
    require_bounded_int,
    require_choice,
    require_limit,
    require_positive_id,
)

PERIOD_STATUSES = ("open", "submitted", "approved", "exported", "locked")
ENTRY_KINDS = ("regular", "overtime", "on_call", "leave")
MAX_PERIOD_DAYS = 366
MAX_HOURLY_CENTS = 1_000_000

_PERIOD_SELECT = (
    "SELECT p.id, p.branch_id, b.code AS branch_code, p.starts_on, p.ends_on,"
    " p.status, p.created_by, p.submitted_by, p.submitted_at, p.approved_by,"
    " p.approved_at, p.exported_at, p.created_at,"
    " (SELECT COUNT(*) FROM timesheet_entries e WHERE e.period_id = p.id) AS entry_count,"
    " COALESCE((SELECT SUM(minutes) FROM timesheet_entries e"
    "           WHERE e.period_id = p.id), 0) AS total_minutes"
    " FROM timesheet_periods p JOIN branches b ON b.id = p.branch_id"
)
_ENTRY_SELECT = (
    "SELECT e.id, e.period_id, e.staff_id, s.full_name AS staff_name, e.shift_id,"
    " e.work_date, e.minutes, e.kind, e.source, e.note, e.created_by, e.created_at"
    " FROM timesheet_entries e JOIN staff s ON s.id = e.staff_id"
)
_RATE_SELECT = (
    "SELECT r.id, r.staff_id, s.full_name AS staff_name, r.hourly_cents,"
    " r.effective_from, r.created_by, r.created_at"
    " FROM pay_rates r JOIN staff s ON s.id = r.staff_id"
)


def fetch_period(store: Store, period_id: int) -> dict[str, Any]:
    require_positive_id(period_id, field="timesheet period id")
    return fetch_dict(
        store,
        _PERIOD_SELECT + " WHERE p.id = ?",
        (period_id,),
        missing=f"timesheet period {period_id} does not exist",
    )


def period_entries(store: Store, period_id: int) -> list[dict[str, Any]]:
    return fetch_dicts(
        store,
        _ENTRY_SELECT + " WHERE e.period_id = ? ORDER BY e.work_date, s.full_name, e.id",
        (period_id,),
    )


def fetch_entry(store: Store, entry_id: int) -> dict[str, Any]:
    return fetch_dict(
        store,
        _ENTRY_SELECT + " WHERE e.id = ?",
        (entry_id,),
        missing=f"timesheet entry {entry_id} does not exist",
    )


def get_timesheet(store: Store, period_id: int) -> dict[str, Any]:
    period = fetch_period(store, period_id)
    period["entries"] = period_entries(store, period_id)
    return period


def list_timesheets(
    store: Store,
    *,
    branch: str | int | None = None,
    status: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    require_choice(status, PERIOD_STATUSES, field="status")
    require_limit(limit)
    branch_id = branch_filter_id(store, branch)
    return fetch_dicts(
        store,
        _PERIOD_SELECT + " WHERE (? IS NULL OR p.branch_id = ?) AND (? IS NULL OR p.status = ?)"
        " ORDER BY p.starts_on DESC, p.id DESC LIMIT ?",
        (branch_id, branch_id, status, status, limit),
    )


def create_timesheet(
    store: Store,
    *,
    actor: str,
    starts_on: str,
    ends_on: str,
    branch: str | int | None = None,
) -> dict[str, Any]:
    with mutation(store, actor) as actor:
        start = parse_date(starts_on, field="starts on")
        end = parse_date(ends_on, field="ends on")
        if end < start:
            raise ValidationError("ends on must not be before starts on")
        if (end - start).days + 1 > MAX_PERIOD_DAYS:
            raise ValidationError(f"a timesheet period is at most {MAX_PERIOD_DAYS} days")
        site = resolve_branch(store, branch, require_active=True)
        clash = store.connection.execute(
            "SELECT id, starts_on, ends_on FROM timesheet_periods"
            " WHERE branch_id = ? AND starts_on <= ? AND ends_on >= ?"
            " ORDER BY starts_on, id LIMIT 1",
            (site["id"], end.isoformat(), start.isoformat()),
        ).fetchone()
        if clash is not None:
            raise ConflictError(
                f"branch {site['code']} already has timesheet period {clash['id']}"
                f" from {clash['starts_on']} to {clash['ends_on']} overlapping"
                f" {start.isoformat()} to {end.isoformat()}"
            )
        period_id = insert_row(
            store,
            "INSERT INTO timesheet_periods (branch_id, starts_on, ends_on, status,"
            " created_by, created_at) VALUES (?, ?, ?, 'open', ?, ?)",
            (site["id"], start.isoformat(), end.isoformat(), actor, now_iso()),
        )
        audit_now(
            store,
            actor,
            "create",
            "timesheet_period",
            period_id,
            f"{site['code']} {start.isoformat()}..{end.isoformat()}",
        )
    return fetch_period(store, period_id)


def require_open_period(period: dict[str, Any], verb: str) -> None:
    """Entries change only while open; every later state is a record."""
    if period["status"] != "open":
        raise InvalidStateError(
            f"timesheet period {period['id']} is {period['status']};"
            f" entries can only {verb} while it is open"
        )


def _rate_row(store: Store, staff_id: int, effective_from: str) -> dict[str, Any]:
    row = fetch_dict(
        store,
        _RATE_SELECT + " WHERE r.staff_id = ? AND r.effective_from = ?",
        (staff_id, effective_from),
        missing=f"staff member {staff_id} has no pay rate from {effective_from}",
    )
    return add_formatted_cents(row, "hourly_cents")


def set_pay_rate(
    store: Store,
    *,
    actor: str,
    staff_id: int,
    hourly: str,
    effective_from: str,
) -> dict[str, Any]:
    """State (or correct) one staff member's hourly rate from a date."""
    actor = require_actor(actor)
    cents = require_bounded_int(
        parse_cents(hourly, field="hourly rate"),
        field="hourly rate cents",
        minimum=1,
        maximum=MAX_HOURLY_CENTS,
    )
    effective = parse_date(effective_from, field="effective from").isoformat()
    with store.transaction():
        member = get_staff(store, staff_id)
        existing = store.connection.execute(
            "SELECT id FROM pay_rates WHERE staff_id = ? AND effective_from = ?",
            (staff_id, effective),
        ).fetchone()
        store.connection.execute(
            "INSERT INTO pay_rates (staff_id, hourly_cents, effective_from,"
            " created_by, created_at) VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(staff_id, effective_from) DO UPDATE SET"
            " hourly_cents = excluded.hourly_cents, created_by = excluded.created_by",
            (staff_id, cents, effective, actor, now_iso()),
        )
        rate = _rate_row(store, staff_id, effective)
        audit_now(
            store,
            actor,
            "update" if existing is not None else "create",
            "pay_rate",
            int(rate["id"]),
            f"{member['full_name']} {cents} cents from {effective}",
        )
    return rate


def list_pay_rates(
    store: Store, *, staff_id: int | None = None, limit: int = 500
) -> list[dict[str, Any]]:
    require_limit(limit)
    if staff_id is not None:
        get_staff(store, staff_id)
    rows = fetch_dicts(
        store,
        _RATE_SELECT + " WHERE (? IS NULL OR r.staff_id = ?)"
        " ORDER BY s.full_name, r.effective_from, r.id LIMIT ?",
        (staff_id, staff_id, limit),
    )
    return [add_formatted_cents(row, "hourly_cents") for row in rows]


def effective_rate_cents(store: Store, staff_id: int, work_date: str) -> int | None:
    """The hourly cents in force for one person on one day, if any."""
    row = store.connection.execute(
        "SELECT hourly_cents FROM pay_rates"
        " WHERE staff_id = ? AND effective_from <= ?"
        " ORDER BY effective_from DESC, id DESC LIMIT 1",
        (staff_id, work_date),
    ).fetchone()
    return int(row[0]) if row is not None else None
