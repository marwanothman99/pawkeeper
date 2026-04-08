"""Equipment summaries: assets, faults and maintenance cost.

Every branch and every category appears with zeroes included, so a
quiet site or category reads as zero rather than vanishing. Fault
ageing buckets unresolved faults by whole days since report at the
as-of date; the optional period bounds faults by reported date and
records by performed date. Downtime is resolved faults only - an
open fault has an age, not yet a downtime.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from vetora.common import count_columns, dimension_rows, fetch_results
from vetora.equipment import ASSET_CATEGORIES
from vetora.results_equipment import (
    AssetBranchSummary,
    AssetCategorySummary,
    FaultBranchSummary,
    FaultCategorySummary,
    MaintenanceCostBranchSummary,
    MaintenanceCostCategorySummary,
    asset_branch_summary_from_row,
    asset_category_summary_from_row,
    cost_branch_summary_from_row,
    cost_category_summary_from_row,
    fault_branch_summary_from_row,
    fault_category_summary_from_row,
)
from vetora.store import Store
from vetora.validation import optional_period_bounds, parse_as_of

_Result = TypeVar("_Result")

# The two summary dimensions, as closed SQL literals: the SELECT
# head, the dimension source, how assets join it, the grouping and
# ordering, and the predicate scoping the asset-count subqueries.
_DIMENSIONS: dict[str, tuple[str, str, str, str, str, str]] = {
    "branch": (
        "br.id AS branch_id, br.code AS branch_code",
        "branches br",
        "a.branch_id = br.id",
        "br.id",
        "br.code",
        "fa.branch_id = br.id",
    ),
    "category": (
        "dim.category",
        f"({dimension_rows(ASSET_CATEGORIES, 'category')}) dim",
        "a.category = dim.category",
        "dim.category",
        "dim.ord",
        "fa.category = dim.category",
    ),
}


def _dimension_summary(
    store: Store,
    dimension: str,
    counts: str,
    extra_join: str,
    params: dict[str, Any],
    convert: Callable[..., _Result],
) -> list[_Result]:
    """One zero-row summary over a dimension, in one place.

    Assets left-join the dimension so quiet branches/categories
    read as zero; ``extra_join`` left-joins the counted rows
    (faults, records) with their period bound in the ON clause, so
    an asset with no matching rows still counts as zero.
    """
    head, source, join, group, order, _predicate = _DIMENSIONS[dimension]
    return fetch_results(
        store,
        f"SELECT {head},"  # noqa: S608 - closed literals above
        + counts
        + f" FROM {source} LEFT JOIN equipment_assets a ON {join}"
        + extra_join
        + f" GROUP BY {group} ORDER BY {order}",
        params,
        convert=convert,
    )


def _asset_summary(
    store: Store,
    dimension: str,
    as_of: str | None,
    convert: Callable[..., _Result],
) -> list[_Result]:
    predicate = _DIMENSIONS[dimension][5]
    return _dimension_summary(
        store,
        dimension,
        _asset_counts(predicate),
        "",
        {"today": parse_as_of(as_of).isoformat()},
        convert,
    )


def _asset_counts(predicate: str) -> str:
    """Asset/fault/overdue counts; ``predicate`` scopes the subqueries."""
    # ``predicate`` is a closed literal from the two callers below.
    return (
        " COUNT(a.id) AS assets,"  # noqa: S608
        + count_columns(
            "a",
            "status",
            (
                ("in_service", "in_service"),
                ("out_of_service", "out_of_service"),
                ("retired", "retired"),
            ),
        )
        + " (SELECT COUNT(*) FROM fault_reports f"  # noqa: S608
        "   JOIN equipment_assets fa ON fa.id = f.asset_id"
        f"   WHERE f.status != 'resolved' AND {predicate}) AS open_faults,"
        " (SELECT COUNT(*) FROM fault_reports f"
        "   JOIN equipment_assets fa ON fa.id = f.asset_id"
        "   WHERE f.status != 'resolved' AND f.severity = 'critical'"
        f"   AND {predicate}) AS critical_open_faults,"
        " (SELECT COUNT(*) FROM maintenance_schedule_due d"
        "   WHERE d.active = 1 AND d.asset_status != 'retired'"
        "   AND d.next_due_on < :today"
        f"   AND {predicate.replace('fa.', 'd.')}) AS overdue_schedules"
    )


def asset_branch_summary(store: Store, *, as_of: str | None = None) -> list[AssetBranchSummary]:
    """Assets, open faults and overdue schedules per branch, zeroes in."""
    return _asset_summary(store, "branch", as_of, asset_branch_summary_from_row)


def asset_category_summary(store: Store, *, as_of: str | None = None) -> list[AssetCategorySummary]:
    """Assets, open faults and overdue schedules per category, zeroes in."""
    return _asset_summary(store, "category", as_of, asset_category_summary_from_row)


_FAULT_COUNTS = (
    " COUNT(f.id) AS faults,"
    + count_columns(
        "f",
        "status",
        (("open", "open"), ("in_progress", "in_progress"), ("resolved", "resolved")),
    )
    + count_columns(
        "f",
        "severity",
        (("low", "low"), ("medium", "medium"), ("high", "high"), ("critical", "critical")),
    )
    + "".join(
        f" COALESCE(SUM(f.status != 'resolved' AND f.severity = '{severity}'), 0)"
        f" AS open_{severity},"
        for severity in ("low", "medium", "high", "critical")
    )
    + " COALESCE(SUM(f.status != 'resolved'"
    "  AND julianday(:today) - julianday(date(f.reported_at)) <= 1), 0)"
    " AS aged_0_1_days,"
    " COALESCE(SUM(f.status != 'resolved'"
    "  AND julianday(:today) - julianday(date(f.reported_at)) BETWEEN 2 AND 7), 0)"
    " AS aged_2_7_days,"
    " COALESCE(SUM(f.status != 'resolved'"
    "  AND julianday(:today) - julianday(date(f.reported_at)) BETWEEN 8 AND 30), 0)"
    " AS aged_8_30_days,"
    " COALESCE(SUM(f.status != 'resolved'"
    "  AND julianday(:today) - julianday(date(f.reported_at)) > 30), 0)"
    " AS aged_over_30_days,"
    " MIN(CASE WHEN f.status != 'resolved' THEN f.reported_at END)"
    " AS oldest_open_reported_at,"
    " ROUND(AVG(CASE WHEN f.resolved_at IS NOT NULL THEN"
    "  (julianday(f.resolved_at) - julianday(f.reported_at)) * 1440 END), 1)"
    " AS average_resolution_minutes,"
    " COALESCE(SUM(CASE WHEN f.resolved_at IS NOT NULL THEN"
    "  CAST((julianday(f.resolved_at) - julianday(f.reported_at)) * 1440"
    "  AS INTEGER) END), 0) AS total_downtime_minutes"
)
_FAULT_PERIOD = " AND (:start IS NULL OR (f.reported_at >= :start AND f.reported_at < :end))"


def _fault_summary_params(
    from_date: str | None, to_date: str | None, as_of: str | None
) -> dict[str, Any]:
    start, end = optional_period_bounds(from_date, to_date)
    return {"start": start, "end": end, "today": parse_as_of(as_of).isoformat()}


def fault_branch_summary(
    store: Store,
    *,
    from_date: str | None = None,
    to_date: str | None = None,
    as_of: str | None = None,
) -> list[FaultBranchSummary]:
    """Fault counts, severity, ageing and downtime per branch, zeroes in."""
    return _dimension_summary(
        store,
        "branch",
        _FAULT_COUNTS,
        " LEFT JOIN fault_reports f ON f.asset_id = a.id" + _FAULT_PERIOD,
        _fault_summary_params(from_date, to_date, as_of),
        fault_branch_summary_from_row,
    )


def fault_category_summary(
    store: Store,
    *,
    from_date: str | None = None,
    to_date: str | None = None,
    as_of: str | None = None,
) -> list[FaultCategorySummary]:
    """Fault counts, severity, ageing and downtime per category, zeroes in."""
    return _dimension_summary(
        store,
        "category",
        _FAULT_COUNTS,
        " LEFT JOIN fault_reports f ON f.asset_id = a.id" + _FAULT_PERIOD,
        _fault_summary_params(from_date, to_date, as_of),
        fault_category_summary_from_row,
    )


_COST_COUNTS = (
    " COUNT(r.id) AS records,"
    + count_columns(
        "r",
        "result",
        (("pass", "pass_count"), ("fail", "fail_count"), ("conditional", "conditional_count")),
    )
    + " COALESCE(SUM(r.performed_by_staff_id IS NOT NULL), 0) AS staff_records,"
    " COALESCE(SUM(r.external_provider IS NOT NULL), 0) AS external_records,"
    " COALESCE(SUM(r.cost_cents), 0) AS total_cost_cents,"
    " CAST(ROUND(AVG(r.cost_cents)) AS INTEGER) AS average_cost_cents"
)
_COST_PERIOD = " AND (:start IS NULL OR (r.performed_at >= :start AND r.performed_at < :end))"


def maintenance_cost_branch_summary(
    store: Store, *, from_date: str | None = None, to_date: str | None = None
) -> list[MaintenanceCostBranchSummary]:
    """Maintenance cost and outcomes per branch over a period, zeroes in."""
    start, end = optional_period_bounds(from_date, to_date)
    return _dimension_summary(
        store,
        "branch",
        _COST_COUNTS,
        " LEFT JOIN maintenance_records r ON r.asset_id = a.id" + _COST_PERIOD,
        {"start": start, "end": end},
        cost_branch_summary_from_row,
    )


def maintenance_cost_category_summary(
    store: Store, *, from_date: str | None = None, to_date: str | None = None
) -> list[MaintenanceCostCategorySummary]:
    """Maintenance cost and outcomes per category over a period, zeroes in."""
    start, end = optional_period_bounds(from_date, to_date)
    return _dimension_summary(
        store,
        "category",
        _COST_COUNTS,
        " LEFT JOIN maintenance_records r ON r.asset_id = a.id" + _COST_PERIOD,
        {"start": start, "end": end},
        cost_category_summary_from_row,
    )
