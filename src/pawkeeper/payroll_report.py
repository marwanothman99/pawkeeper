"""Timesheet report and payroll export: overtime flags, exact gross.

Overtime is derived, never stored (a manual ``overtime`` entry kind
aside): worked minutes - ``regular`` plus ``overtime`` kinds, so
leave and on-call do not manufacture overtime - past 8 hours in a
day or past 40 hours in an ISO week. Both figures are reported and
``overtime_minutes`` is the larger, so the same hour is never counted
twice. Overtime carries no premium multiplier here: it is flagged
for whoever runs payroll, and gross pays every minute at the rate in
force on its work date.

Gross is exact integer arithmetic. Each entry contributes
``minutes * hourly_cents`` to a per-person numerator (rates may change
mid-period); the staff total is that numerator over 60, rounded
half-up once per person, never per entry. A person with a work date
no rate covers gets ``gross_cents = None`` and a ``missing_rates``
row naming the dates - a partial answer, labelled partial - and
export refuses outright rather than writing a file that underpays.
Export is approved -> exported, one shot: the CSV is formula-
neutralised and written ``0600`` like every other export, and the
period can then only be locked.
"""

from __future__ import annotations

import csv
import io
import json
from collections import defaultdict
from pathlib import Path
from typing import Any, TypedDict

from pawkeeper.common import audit_now, fetch_results, now_iso
from pawkeeper.common_guards import require_transition
from pawkeeper.errors import InvalidStateError
from pawkeeper.money import format_cents
from pawkeeper.payroll import ENTRY_KINDS, fetch_period, period_entries
from pawkeeper.payroll_lifecycle import PERIOD_TRANSITIONS
from pawkeeper.results_workforce import (
    MissingRate,
    StaffPayrollTotal,
    TimesheetExport,
    TimesheetReport,
    pay_rate_from_row,
)
from pawkeeper.rota import OVERTIME_WEEKLY_MINUTES, week_start_for
from pawkeeper.store import Store
from pawkeeper.transfer_files import csv_cell, write_private
from pawkeeper.validation import parse_date, require_actor

DAILY_OVERTIME_MINUTES = 8 * 60
WORKED_KINDS = ("regular", "overtime")
_CSV_FIELDS = (
    "period_id",
    "branch_code",
    "starts_on",
    "ends_on",
    "staff_id",
    "staff_name",
    "total_minutes",
    "worked_minutes",
    "overtime_minutes",
    "gross_cents",
    "gross",
)


def _rates_by_staff(store: Store, staff_ids: list[int]) -> dict[int, list[tuple[str, int]]]:
    rates: dict[int, list[tuple[str, int]]] = defaultdict(list)
    if not staff_ids:
        return rates
    rows = fetch_results(
        store,
        "SELECT staff_id, hourly_cents, effective_from FROM pay_rates"
        " WHERE staff_id IN (SELECT value FROM json_each(?))"
        " ORDER BY staff_id, effective_from, id",
        (json.dumps(staff_ids),),
        convert=pay_rate_from_row,
    )
    for row in rows:
        rates[row["staff_id"]].append((row["effective_from"], row["hourly_cents"]))
    return rates


def _rate_on(rates: list[tuple[str, int]], work_date: str) -> int | None:
    in_force: int | None = None
    for effective_from, hourly_cents in rates:
        if effective_from > work_date:
            break
        in_force = hourly_cents
    return in_force


class _PersonAccumulator(TypedDict):
    staff_id: int
    staff_name: str
    minutes_by_kind: dict[str, int]
    daily_worked: defaultdict[str, int]
    weekly_worked: defaultdict[str, int]
    numerator: int
    missing_dates: set[str]


def _staff_totals(
    entries: list[dict[str, Any]], rates: dict[int, list[tuple[str, int]]]
) -> list[StaffPayrollTotal]:
    people: dict[int, _PersonAccumulator] = {}
    for entry in entries:
        person = people.setdefault(
            int(entry["staff_id"]),
            {
                "staff_id": int(entry["staff_id"]),
                "staff_name": entry["staff_name"],
                "minutes_by_kind": dict.fromkeys(ENTRY_KINDS, 0),
                "daily_worked": defaultdict(int),
                "weekly_worked": defaultdict(int),
                "numerator": 0,
                "missing_dates": set(),
            },
        )
        minutes = int(entry["minutes"])
        person["minutes_by_kind"][str(entry["kind"])] += minutes
        if entry["kind"] in WORKED_KINDS:
            day = parse_date(str(entry["work_date"]), field="work date")
            person["daily_worked"][day.isoformat()] += minutes
            person["weekly_worked"][week_start_for(day).isoformat()] += minutes
        rate = _rate_on(rates.get(int(entry["staff_id"]), []), str(entry["work_date"]))
        if rate is None:
            person["missing_dates"].add(str(entry["work_date"]))
        else:
            person["numerator"] += minutes * rate
    totals: list[StaffPayrollTotal] = []
    for person in sorted(people.values(), key=lambda item: (item["staff_name"], item["staff_id"])):
        daily_ot = sum(
            max(0, total - DAILY_OVERTIME_MINUTES) for total in person["daily_worked"].values()
        )
        weekly_ot = sum(
            max(0, total - OVERTIME_WEEKLY_MINUTES) for total in person["weekly_worked"].values()
        )
        missing = sorted(person["missing_dates"])
        # Half-up once per person: (numerator + 30) // 60 for positives.
        gross = None if missing else (person["numerator"] + 30) // 60
        totals.append(
            {
                "staff_id": person["staff_id"],
                "staff_name": person["staff_name"],
                "minutes_by_kind": person["minutes_by_kind"],
                "total_minutes": sum(person["minutes_by_kind"].values()),
                "worked_minutes": sum(person["minutes_by_kind"][kind] for kind in WORKED_KINDS),
                "daily_overtime_minutes": daily_ot,
                "weekly_overtime_minutes": weekly_ot,
                "overtime_minutes": max(daily_ot, weekly_ot),
                "gross_cents": gross,
                "gross": format_cents(gross) if gross is not None else None,
                "missing_rate_dates": missing,
            }
        )
    return totals


def timesheet_report(store: Store, period_id: int) -> TimesheetReport:
    """Per-person minutes, overtime flags and gross for one period."""
    period = fetch_period(store, period_id)
    entries = period_entries(store, period_id)
    staff_ids = sorted({int(entry["staff_id"]) for entry in entries})
    staff = _staff_totals(entries, _rates_by_staff(store, staff_ids))
    missing: list[MissingRate] = [
        {
            "staff_id": person["staff_id"],
            "staff_name": person["staff_name"],
            "work_dates": person["missing_rate_dates"],
        }
        for person in staff
        if person["missing_rate_dates"]
    ]
    return {
        "period_id": period_id,
        "branch_code": str(period["branch_code"]),
        "starts_on": str(period["starts_on"]),
        "ends_on": str(period["ends_on"]),
        "status": str(period["status"]),
        "rounding": "half_up_per_staff_total",
        "complete": not missing,
        "missing_rates": missing,
        "staff": staff,
        "total_minutes": sum(person["total_minutes"] for person in staff),
        "total_overtime_minutes": sum(person["overtime_minutes"] for person in staff),
        "total_gross_cents": (
            None if missing else sum(person["gross_cents"] or 0 for person in staff)
        ),
    }


def export_timesheet(store: Store, *, actor: str, period_id: int, out_path: str) -> TimesheetExport:
    """Write the payroll CSV for an approved period and mark it exported."""
    actor = require_actor(actor)
    period = fetch_period(store, period_id)
    require_transition(
        PERIOD_TRANSITIONS, f"timesheet period {period_id}", str(period["status"]), "exported"
    )
    report = timesheet_report(store, period_id)
    if report["missing_rates"]:
        named = ", ".join(
            f"staff {item['staff_id']} ({item['staff_name']})" for item in report["missing_rates"]
        )
        raise InvalidStateError(
            f"cannot export timesheet period {period_id}: no pay rate in force"
            f" for {named}; set a rate covering their work dates first"
        )
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(_CSV_FIELDS))
    writer.writeheader()
    for person in report["staff"]:
        row: dict[str, Any] = {
            "period_id": period_id,
            "branch_code": period["branch_code"],
            "starts_on": period["starts_on"],
            "ends_on": period["ends_on"],
            "staff_id": person["staff_id"],
            "staff_name": person["staff_name"],
            "total_minutes": person["total_minutes"],
            "worked_minutes": person["worked_minutes"],
            "overtime_minutes": person["overtime_minutes"],
            "gross_cents": person["gross_cents"],
            "gross": person["gross"],
        }
        writer.writerow({key: csv_cell(value) for key, value in row.items()})
    # File first, status second: a failed write leaves the period
    # approved and exportable, never exported-without-a-file.
    write_private(Path(out_path), buffer.getvalue())
    with store.transaction():
        current = fetch_period(store, period_id)
        require_transition(
            PERIOD_TRANSITIONS, f"timesheet period {period_id}", str(current["status"]), "exported"
        )
        store.connection.execute(
            "UPDATE timesheet_periods SET status = 'exported', exported_at = ?" " WHERE id = ?",
            (now_iso(), period_id),
        )
        audit_now(
            store,
            actor,
            "export",
            "timesheet_period",
            period_id,
            f"{len(report['staff'])} staff {report['total_gross_cents']} cents to {out_path}",
        )
    return {
        "period_id": period_id,
        "branch_code": str(period["branch_code"]),
        "status": "exported",
        "path": out_path,
        "rows": len(report["staff"]),
        "total_minutes": report["total_minutes"],
        "total_overtime_minutes": report["total_overtime_minutes"],
        "total_gross_cents": report["total_gross_cents"],
        "total_gross": format_cents(report["total_gross_cents"] or 0),
        "staff": report["staff"],
    }
