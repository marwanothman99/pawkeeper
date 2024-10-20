"""Timesheet entries: generation from the rota, manual rows, lifecycle.

Generation reads the branch's published and completed shifts
overlapping the period - planned shifts are a draft nobody worked,
cancelled shifts were not worked, so neither pays. A shift becomes
one entry: minutes clipped to the period, attributed to the UTC day
the clipped part starts (a night shift's hours belong to the day it
began, matching how the rota splits weeks). Regeneration is
idempotent and reconciling: new shifts are added, changed shifts
update their entry's staff, day and minutes, shifts that stopped
qualifying (cancelled, moved out) lose their entry, and manual
entries are never touched. The result counts each outcome, so a
second run reporting all unchanged is the proof nothing duplicated.

One day holds at most 1440 minutes per person across every entry in
the period. A manual entry that would cross it refuses, and so does
a generation whose rota minutes plus the manual rows already present
would cross it - the whole generation writes nothing rather than
paying a day twice and reporting success.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from typing import Any

from vetora.common import audit_now, fetch_dicts, now_iso
from vetora.errors import ConflictError, NotFoundError, ValidationError
from vetora.payroll import (
    ENTRY_KINDS,
    fetch_entry,
    fetch_period,
    period_entries,
    require_open_period,
)
from vetora.registry import get_staff
from vetora.store import Store
from vetora.validation import (
    format_instant,
    optional_text,
    parse_date,
    parse_instant,
    require_actor,
    require_bounded_int,
    require_choice,
    require_positive_id,
)

DAILY_CAP_MINUTES = 1440


def _desired_entries(store: Store, period: dict[str, Any]) -> dict[int, tuple[int, str, int]]:
    """Shift id -> (staff id, work date, clipped minutes) for the rota."""
    first = parse_date(str(period["starts_on"]), field="starts on")
    last = parse_date(str(period["ends_on"]), field="ends on")
    lo = datetime.combine(first, time.min, tzinfo=timezone.utc)
    hi = datetime.combine(last + timedelta(days=1), time.min, tzinfo=timezone.utc)
    shifts = fetch_dicts(
        store,
        "SELECT id, staff_id, starts_at, ends_at FROM shifts"
        " WHERE branch_id = ? AND status IN ('published', 'completed')"
        " AND starts_at < ? AND ends_at > ? ORDER BY starts_at, id",
        (period["branch_id"], format_instant(hi), format_instant(lo)),
    )
    desired: dict[int, tuple[int, str, int]] = {}
    for shift in shifts:
        start = max(parse_instant(str(shift["starts_at"]), field="starts at"), lo)
        end = min(parse_instant(str(shift["ends_at"]), field="ends at"), hi)
        minutes = int((end - start).total_seconds() // 60)
        if minutes > 0:
            desired[int(shift["id"])] = (
                int(shift["staff_id"]),
                start.date().isoformat(),
                minutes,
            )
    return desired


def _refuse_over_cap(
    manual: list[dict[str, Any]], desired: dict[int, tuple[int, str, int]]
) -> None:
    daily: dict[tuple[int, str], int] = {}
    for entry in manual:
        key = (int(entry["staff_id"]), str(entry["work_date"]))
        daily[key] = daily.get(key, 0) + int(entry["minutes"])
    for staff_id, work_date, minutes in desired.values():
        key = (staff_id, work_date)
        daily[key] = daily.get(key, 0) + minutes
    for (staff_id, work_date), total in sorted(daily.items()):
        if total > DAILY_CAP_MINUTES:
            raise ConflictError(
                f"staff member {staff_id} would have {total} minutes on"
                f" {work_date}; a day holds at most {DAILY_CAP_MINUTES} -"
                " remove the manual entry or fix the rota first"
            )


def generate_timesheet_entries(store: Store, *, actor: str, period_id: int) -> dict[str, Any]:
    """Reconcile rota entries with the published rota; manual rows stay."""
    actor = require_actor(actor)
    counts = {"created": 0, "updated": 0, "removed": 0, "unchanged": 0}
    with store.transaction():
        period = fetch_period(store, period_id)
        require_open_period(period, "be generated")
        desired = _desired_entries(store, period)
        existing = period_entries(store, period_id)
        rota_rows = {int(row["shift_id"]): row for row in existing if row["source"] == "rota"}
        _refuse_over_cap([row for row in existing if row["source"] == "manual"], desired)
        for shift_id, row in rota_rows.items():
            if shift_id not in desired:
                store.connection.execute("DELETE FROM timesheet_entries WHERE id = ?", (row["id"],))
                counts["removed"] += 1
        for shift_id, (staff_id, work_date, minutes) in desired.items():
            existing_row = rota_rows.get(shift_id)
            if existing_row is None:
                store.connection.execute(
                    "INSERT INTO timesheet_entries (period_id, staff_id, shift_id,"
                    " work_date, minutes, kind, source, note, created_by, created_at)"
                    " VALUES (?, ?, ?, ?, ?, 'regular', 'rota', NULL, ?, ?)",
                    (period_id, staff_id, shift_id, work_date, minutes, actor, now_iso()),
                )
                counts["created"] += 1
            elif (existing_row["staff_id"], existing_row["work_date"], existing_row["minutes"]) != (
                staff_id,
                work_date,
                minutes,
            ):
                store.connection.execute(
                    "UPDATE timesheet_entries SET staff_id = ?, work_date = ?,"
                    " minutes = ? WHERE id = ?",
                    (staff_id, work_date, minutes, existing_row["id"]),
                )
                counts["updated"] += 1
            else:
                counts["unchanged"] += 1
        audit_now(
            store,
            actor,
            "generate",
            "timesheet_period",
            period_id,
            " ".join(f"{name}={value}" for name, value in counts.items()),
        )
    refreshed = fetch_period(store, period_id)
    return {
        "period_id": period_id,
        "branch_code": refreshed["branch_code"],
        "status": refreshed["status"],
        **counts,
        "entry_count": refreshed["entry_count"],
        "total_minutes": refreshed["total_minutes"],
    }


def add_timesheet_entry(
    store: Store,
    *,
    actor: str,
    period_id: int,
    staff_id: int,
    work_date: str,
    minutes: int,
    kind: str = "regular",
    note: str | None = None,
) -> dict[str, Any]:
    """One hand-typed row: overtime, on-call, leave or a correction."""
    actor = require_actor(actor)
    day = parse_date(work_date, field="work date")
    clean_minutes = require_bounded_int(
        minutes, field="minutes", minimum=1, maximum=DAILY_CAP_MINUTES
    )
    require_choice(kind, ENTRY_KINDS, field="kind")
    clean_note = optional_text(note, field="note", max_length=300)
    with store.transaction():
        period = fetch_period(store, period_id)
        require_open_period(period, "be added")
        if not str(period["starts_on"]) <= day.isoformat() <= str(period["ends_on"]):
            raise ValidationError(
                f"work date {day.isoformat()} is outside period {period_id}"
                f" ({period['starts_on']} to {period['ends_on']})"
            )
        get_staff(store, staff_id)
        already = int(
            store.connection.execute(
                "SELECT COALESCE(SUM(minutes), 0) FROM timesheet_entries"
                " WHERE period_id = ? AND staff_id = ? AND work_date = ?",
                (period_id, staff_id, day.isoformat()),
            ).fetchone()[0]
        )
        if already + clean_minutes > DAILY_CAP_MINUTES:
            raise ConflictError(
                f"staff member {staff_id} already has {already} minutes on"
                f" {day.isoformat()}; adding {clean_minutes} would pass"
                f" the {DAILY_CAP_MINUTES}-minute day"
            )
        cursor = store.connection.execute(
            "INSERT INTO timesheet_entries (period_id, staff_id, shift_id, work_date,"
            " minutes, kind, source, note, created_by, created_at)"
            " VALUES (?, ?, NULL, ?, ?, ?, 'manual', ?, ?, ?)",
            (
                period_id,
                staff_id,
                day.isoformat(),
                clean_minutes,
                kind,
                clean_note,
                actor,
                now_iso(),
            ),
        )
        entry_id = int(cursor.lastrowid or 0)
        audit_now(
            store,
            actor,
            "add_entry",
            "timesheet_period",
            period_id,
            f"staff {staff_id} {day.isoformat()} {kind} {clean_minutes}m",
        )
    return fetch_entry(store, entry_id)


def remove_timesheet_entry(
    store: Store, *, actor: str, period_id: int, entry_id: int
) -> dict[str, Any]:
    actor = require_actor(actor)
    require_positive_id(entry_id, field="entry id")
    with store.transaction():
        period = fetch_period(store, period_id)
        require_open_period(period, "be removed")
        entry = fetch_entry(store, entry_id)
        if int(entry["period_id"]) != period_id:
            raise NotFoundError(f"timesheet period {period_id} has no entry {entry_id}")
        store.connection.execute("DELETE FROM timesheet_entries WHERE id = ?", (entry_id,))
        audit_now(
            store,
            actor,
            "remove_entry",
            "timesheet_period",
            period_id,
            f"entry {entry_id} staff {entry['staff_id']} {entry['minutes']}m",
        )
    return {"period_id": period_id, "entry_id": entry_id, "removed": True}
