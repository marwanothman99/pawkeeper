"""Rota coverage and hours reporting over published shifts.

Coverage answers, per branch and UTC day, who was rostered by role and
how much of the operating window had no veterinarian. The window is a
documented constant (08:00-20:00 UTC), not a per-branch setting: branch
timezones are recorded for display and nothing converts with them yet,
so inventing local windows would claim precision the data does not
have. Only published and completed shifts cover a day; a draft plan
covers nobody. A shift crossing midnight is split at the day boundary,
and overlapping veterinarian shifts union rather than double-count.

Hours answers, per staff member and ISO week, how much they are
rostered (planned, published and completed all count, split at the
week boundary) and how much of that is overtime past
``OVERTIME_WEEKLY_MINUTES``. The weekly cap in ``pawkeeper.rota`` refuses
assignments past 48 hours, so overtime here is the 40-48 hour band a
manager may still choose to pay for.
"""

from __future__ import annotations

import json
from datetime import datetime, time, timedelta, timezone
from typing import TypedDict

from pawkeeper.branches import branch_filter_id, list_branches
from pawkeeper.common import fetch_results
from pawkeeper.registry import STAFF_ROLES
from pawkeeper.results_branches import Branch
from pawkeeper.results_workforce import (
    CoverageDay,
    CoverageReport,
    DayWithoutVet,
    ShiftRow,
    StaffHours,
    StaffHoursReport,
    shift_from_row,
)
from pawkeeper.rota import OVERTIME_WEEKLY_MINUTES, week_start_for
from pawkeeper.store import Store
from pawkeeper.validation import format_instant, parse_date, parse_instant, period_bounds

OPEN_HOUR = 8
CLOSE_HOUR = 20


def _shifts_overlapping(
    store: Store, start: str, end: str, branch_id: int | None, statuses: tuple[str, ...]
) -> list[ShiftRow]:
    return fetch_results(
        store,
        "SELECT sh.staff_id, s.full_name AS staff_name, sh.branch_id,"
        " b.code AS branch_code, sh.role_on_shift, sh.starts_at, sh.ends_at, sh.status"
        " FROM shifts sh JOIN staff s ON s.id = sh.staff_id"
        " JOIN branches b ON b.id = sh.branch_id"
        " WHERE sh.status IN (SELECT value FROM json_each(?))"
        " AND sh.starts_at < ? AND sh.ends_at > ?"
        " AND (? IS NULL OR sh.branch_id = ?)"
        " ORDER BY b.code, sh.starts_at, sh.id",
        (json.dumps(list(statuses)), end, start, branch_id, branch_id),
        convert=shift_from_row,
    )


def _clip_minutes(
    shift: ShiftRow, lo: datetime, hi: datetime
) -> tuple[datetime, datetime, int] | None:
    start = max(parse_instant(shift["starts_at"], field="starts at"), lo)
    end = min(parse_instant(shift["ends_at"], field="ends at"), hi)
    if end <= start:
        return None
    return start, end, int((end - start).total_seconds() // 60)


def _uncovered_minutes(intervals: list[tuple[datetime, datetime]], day: datetime) -> int:
    """Minutes of the operating window no interval covers (unioned)."""
    opens = day + timedelta(hours=OPEN_HOUR)
    closes = day + timedelta(hours=CLOSE_HOUR)
    clipped = sorted(
        (max(start, opens), min(end, closes))
        for start, end in intervals
        if min(end, closes) > max(start, opens)
    )
    covered = 0
    cursor = opens
    for start, end in clipped:
        if end <= cursor:
            continue
        covered += int((end - max(start, cursor)).total_seconds() // 60)
        cursor = end
    return (CLOSE_HOUR - OPEN_HOUR) * 60 - covered


def coverage_report(
    store: Store,
    *,
    from_date: str,
    to_date: str,
    branch: str | int | None = None,
) -> CoverageReport:
    start_text, end_text, days = period_bounds(from_date, to_date)
    branch_id = branch_filter_id(store, branch)
    branches = [
        item for item in list_branches(store) if branch_id is None or item["id"] == branch_id
    ]
    shifts = _shifts_overlapping(store, start_text, end_text, branch_id, ("published", "completed"))
    first_day = parse_instant(start_text, field="from date")
    report_days: list[CoverageDay] = []
    for site in branches:
        site_shifts = [shift for shift in shifts if shift["branch_id"] == site["id"]]
        for offset in range(days):
            day = first_day + timedelta(days=offset)
            report_days.append(_coverage_day(site, site_shifts, day))
    without_vet: list[DayWithoutVet] = [
        {"branch_code": item["branch_code"], "date": item["date"]}
        for item in report_days
        if item["staff_by_role"]["veterinarian"] == 0
    ]
    return {
        "from": from_date,
        "to": to_date,
        "operating_window": {"opens": f"{OPEN_HOUR:02d}:00", "closes": f"{CLOSE_HOUR:02d}:00"},
        "days": report_days,
        "days_without_vet": without_vet,
        "total_vet_gap_minutes": sum(item["vet_gap_minutes"] for item in report_days),
    }


def _coverage_day(site: Branch, shifts: list[ShiftRow], day: datetime) -> CoverageDay:
    day_end = day + timedelta(days=1)
    minutes = dict.fromkeys(STAFF_ROLES, 0)
    people: dict[str, set[int]] = {role: set() for role in STAFF_ROLES}
    vet_intervals: list[tuple[datetime, datetime]] = []
    count = 0
    for shift in shifts:
        clipped = _clip_minutes(shift, day, day_end)
        if clipped is None:
            continue
        start, end, length = clipped
        role = shift["role_on_shift"]
        minutes[role] += length
        people[role].add(shift["staff_id"])
        count += 1
        if role == "veterinarian":
            vet_intervals.append((start, end))
    gap = _uncovered_minutes(vet_intervals, day)
    return {
        "branch_code": site["code"],
        "date": day.date().isoformat(),
        "shifts": count,
        "staff_by_role": {role: len(people[role]) for role in STAFF_ROLES},
        "minutes_by_role": minutes,
        "vet_covered_minutes": (CLOSE_HOUR - OPEN_HOUR) * 60 - gap,
        "vet_gap_minutes": gap,
    }


class _HoursAccumulator(TypedDict):
    staff_id: int
    staff_name: str
    role: str
    shifts: int
    minutes: int
    branches: set[str]


def staff_hours_report(
    store: Store, *, week_start: str, branch: str | int | None = None
) -> StaffHoursReport:
    """Rostered minutes and overtime per person for one ISO week."""
    monday = week_start_for(parse_date(week_start, field="week start"))
    lo = datetime.combine(monday, time.min, tzinfo=timezone.utc)
    hi = lo + timedelta(days=7)
    branch_id = branch_filter_id(store, branch)
    shifts = _shifts_overlapping(
        store,
        format_instant(lo),
        format_instant(hi),
        branch_id,
        ("planned", "published", "completed"),
    )
    per_staff: dict[int, _HoursAccumulator] = {}
    for shift in shifts:
        clipped = _clip_minutes(shift, lo, hi)
        if clipped is None:
            continue
        entry = per_staff.setdefault(
            shift["staff_id"],
            {
                "staff_id": shift["staff_id"],
                "staff_name": shift["staff_name"],
                "role": shift["role_on_shift"],
                "shifts": 0,
                "minutes": 0,
                "branches": set(),
            },
        )
        entry["shifts"] += 1
        entry["minutes"] += clipped[2]
        entry["branches"].add(shift["branch_code"])
    staff: list[StaffHours] = [
        {
            "staff_id": entry["staff_id"],
            "staff_name": entry["staff_name"],
            "role": entry["role"],
            "shifts": entry["shifts"],
            "minutes": entry["minutes"],
            "branches": sorted(entry["branches"]),
            "overtime_minutes": max(0, entry["minutes"] - OVERTIME_WEEKLY_MINUTES),
        }
        for entry in sorted(
            per_staff.values(), key=lambda item: (item["staff_name"], item["staff_id"])
        )
    ]
    return {
        "week_start": monday.isoformat(),
        "overtime_threshold_minutes": OVERTIME_WEEKLY_MINUTES,
        "staff": staff,
        "total_minutes": sum(item["minutes"] for item in staff),
        "total_overtime_minutes": sum(item["overtime_minutes"] for item in staff),
    }
