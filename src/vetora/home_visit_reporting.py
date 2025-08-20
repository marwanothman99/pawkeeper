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

from vetora.common import fetch_results
from vetora.errors import ValidationError
from vetora.results_home_visits import (
    BranchWorkload,
    StaffWorkload,
    branch_workload_from_row,
    staff_workload_from_row,
)
from vetora.store import Store
from vetora.validation import period_bounds

_AGGREGATES = (
    " COUNT(v.id) AS visits,"
    " COALESCE(SUM(v.status = 'scheduled'), 0) AS scheduled,"
    " COALESCE(SUM(v.status = 'en_route'), 0) AS en_route,"
    " COALESCE(SUM(v.status = 'in_progress'), 0) AS in_progress,"
    " COALESCE(SUM(v.status = 'completed'), 0) AS completed,"
    " COALESCE(SUM(v.status = 'cancelled'), 0) AS cancelled,"
    " COALESCE(SUM(v.status = 'no_show'), 0) AS no_show,"
    " COALESCE(SUM(v.travel_distance_metres), 0) AS travel_distance_metres,"
    " COALESCE(SUM(v.travel_minutes), 0) AS travel_minutes,"
    " COALESCE(SUM(v.visit_fee_cents), 0) AS visit_fees_cents"
)
_PERIOD = " AND (:start IS NULL OR (v.scheduled_start >= :start" " AND v.scheduled_start < :end))"


def _period(from_date: str | None, to_date: str | None) -> dict[str, str | None]:
    if (from_date is None) != (to_date is None):
        raise ValidationError("give both --from and --to, or neither")
    if from_date is None or to_date is None:
        return {"start": None, "end": None}
    start, end, _days = period_bounds(from_date, to_date)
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
