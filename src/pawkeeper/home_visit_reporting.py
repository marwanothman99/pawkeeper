"""Home visit workload: per-staff and per-branch summaries.

Both summaries count visits by status with their travel and fee
totals in one grouped query each, optionally over a reporting period
judged by the scheduled window's start. Staff and branches with no
visits in scope still list with zeroes - a workload summary that
hides the idle hides exactly what it is for - and inactive staff list
too, because a past period's work was still theirs. Fees sum the
quoted visit fees of every visit in scope, cancelled included; the
figure is work booked, not revenue collected.
"""

from __future__ import annotations

from pawkeeper.common import fetch_results
from pawkeeper.common_summaries import count_columns
from pawkeeper.home_visits import STATUSES
from pawkeeper.results_home_visits import (
    BranchWorkload,
    StaffWorkload,
    branch_workload_from_row,
    staff_workload_from_row,
)
from pawkeeper.store import Store
from pawkeeper.validation import optional_period_bounds

_AGGREGATES = (
    " COUNT(v.id) AS visits,"
    + count_columns("v", "status", tuple((status, status) for status in STATUSES))
    + " COALESCE(SUM(v.travel_distance_metres), 0) AS travel_distance_metres,"
    " COALESCE(SUM(v.travel_minutes), 0) AS travel_minutes,"
    " COALESCE(SUM(v.visit_fee_cents), 0) AS visit_fees_cents"
)
_PERIOD = " AND (:start IS NULL OR (v.scheduled_start >= :start" " AND v.scheduled_start < :end))"


def _period(from_date: str | None, to_date: str | None) -> dict[str, str | None]:
    start, end = optional_period_bounds(from_date, to_date)
    return {"start": start, "end": end}


def staff_workload(
    store: Store, *, from_date: str | None = None, to_date: str | None = None
) -> list[StaffWorkload]:
    """Visits per staff member, grouped under their home branch."""
    return fetch_results(
        store,
        "SELECT s.id AS staff_id, s.full_name AS staff_name,"  # noqa: S608 - closed literals
        " s.role AS staff_role, s.branch_id, b.code AS branch_code,"
        + _AGGREGATES
        + " FROM staff s JOIN branches b ON b.id = s.branch_id"
        " LEFT JOIN home_visits v ON v.staff_id = s.id"
        + _PERIOD
        + " GROUP BY s.id ORDER BY b.code, s.full_name, s.id",
        _period(from_date, to_date),
        convert=staff_workload_from_row,
    )


def branch_workload(
    store: Store, *, from_date: str | None = None, to_date: str | None = None
) -> list[BranchWorkload]:
    """Visits per dispatching branch, main branch first."""
    return fetch_results(
        store,
        "SELECT b.id AS branch_id, b.code AS branch_code,"  # noqa: S608 - closed literals
        " b.name AS branch_name," + _AGGREGATES + " FROM branches b"
        " LEFT JOIN home_visits v ON v.branch_id = b.id"
        + _PERIOD
        + " GROUP BY b.id ORDER BY b.is_main DESC, b.code, b.id",
        _period(from_date, to_date),
        convert=branch_workload_from_row,
    )
