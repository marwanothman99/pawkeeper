"""Critical-care reporting: trend, deterioration, overdue, summary.

The trend is the shared SQL ``metric_trend`` over the chart's
observations - first, latest, min, max, average and count per
parameter - with a deterioration verdict derived from first against
latest: pain up by three or more points, or heart rate up by at
least 30% and at least 20 bpm, since the chart began. The overdue
list is active charts whose next observation (last observed, or the
chart start, plus the interval) is past due at the as-of instant.
The branch summary counts charts and observations per branch, zeroes
included, with the overdue count at the same as-of instant.
"""

from __future__ import annotations

from typing import cast

from vetora.branches import branch_filter_id
from vetora.common import fetch_limited, fetch_results, now_iso
from vetora.common_summaries import metric_trend
from vetora.critical_care import CHART_SELECT, get_chart
from vetora.critical_care_observations import list_observations
from vetora.results_triage import (
    BranchMonitoringSummary,
    MonitoringChartDetail,
    MonitoringTrend,
    OverdueMonitoringChart,
    branch_summary_from_row,
    chart_from_row,
)
from vetora.store import Store
from vetora.validation import format_instant, parse_instant

_METRICS = (
    ("heart_rate", "heart_rate", 1),
    ("respiratory_rate", "respiratory_rate", 1),
    ("temperature_tenths", "temperature_c", 10),
    ("spo2_percent", "spo2_percent", 1),
    ("systolic_bp", "systolic_bp", 1),
    ("diastolic_bp", "diastolic_bp", 1),
    ("pain_score", "pain_score", 1),
)


def _deterioration(trend: dict[str, object]) -> list[str]:
    reasons: list[str] = []
    pain = cast(dict[str, object], trend["pain_score"])
    if (
        isinstance(pain["first"], int)
        and isinstance(pain["latest"], int)
        and pain["latest"] - pain["first"] >= 3
    ):
        reasons.append(f"pain_score rose {pain['first']} -> {pain['latest']}")
    heart_rate = cast(dict[str, object], trend["heart_rate"])
    if (
        isinstance(heart_rate["first"], int)
        and isinstance(heart_rate["latest"], int)
        and heart_rate["latest"] - heart_rate["first"] >= 20
        and heart_rate["latest"] >= heart_rate["first"] * 1.3
    ):
        reasons.append(f"heart_rate rose {heart_rate['first']} -> {heart_rate['latest']}")
    return reasons


def chart_trend(store: Store, *, chart_id: int) -> MonitoringTrend:
    """Per-parameter trend over the chart, with deterioration verdict."""
    get_chart(store, chart_id)
    trend = metric_trend(
        store,
        table="monitoring_observations",
        owner_column="chart_id",
        owner_id=chart_id,
        metrics=_METRICS,
        time_column="observed_at",
    )
    trend["chart_id"] = chart_id
    trend["latest_observed_at"] = trend.pop("latest_recorded_at")
    reasons = _deterioration(trend)
    trend["deterioration"] = bool(reasons)
    trend["deterioration_reasons"] = reasons
    return cast(MonitoringTrend, trend)


def chart_detail(store: Store, *, chart_id: int) -> MonitoringChartDetail:
    """The chart with its observations and trend, in one payload."""
    return {
        "chart": get_chart(store, chart_id),
        "observations": list_observations(store, chart_id=chart_id),
        "trend": chart_trend(store, chart_id=chart_id),
    }


def _as_of_stamp(as_of: str | None) -> str:
    return format_instant(parse_instant(as_of, field="as of")) if as_of else now_iso()


def observations_overdue(
    store: Store,
    *,
    as_of: str | None = None,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[OverdueMonitoringChart]:
    """Active charts whose next observation is past due."""
    branch_id = branch_filter_id(store, branch)
    rows = fetch_limited(
        store,
        # CHART_SELECT is a closed literal from vetora.critical_care.
        "SELECT c.*, CAST(ROUND((julianday(:as_of) - julianday(c.next_due_at))"  # noqa: S608
        " * 1440) AS INTEGER) AS minutes_overdue FROM (" + CHART_SELECT + ") c"
        " WHERE c.status = 'active' AND c.next_due_at < :as_of"
        " AND (:branch IS NULL OR c.branch_id = :branch)"
        " ORDER BY c.next_due_at, c.id",
        {"as_of": _as_of_stamp(as_of), "branch": branch_id},
        chart_from_row,
        limit,
    )
    return cast(list[OverdueMonitoringChart], rows)


def branch_summary(store: Store, *, as_of: str | None = None) -> list[BranchMonitoringSummary]:
    """Charts and observations per branch, zeroes included."""
    return fetch_results(
        store,
        "SELECT b.id AS branch_id, b.code AS branch_code, b.name AS branch_name,"
        " COUNT(c.id) AS charts,"
        " COALESCE(SUM(c.status = 'active'), 0) AS active,"
        " COALESCE(SUM(c.status = 'closed'), 0) AS closed,"
        " (SELECT COUNT(*) FROM monitoring_observations m"
        "  JOIN monitoring_charts mc ON mc.id = m.chart_id"
        "  WHERE mc.branch_id = b.id) AS observations,"
        " (SELECT COUNT(*) FROM monitoring_charts oc WHERE oc.branch_id = b.id"
        "  AND oc.status = 'active'"
        "  AND strftime('%Y-%m-%dT%H:%M:%SZ',"
        "      COALESCE((SELECT MAX(m.observed_at) FROM monitoring_observations m"
        "                WHERE m.chart_id = oc.id), oc.started_at),"
        "      '+' || oc.interval_minutes || ' minutes') < :as_of) AS overdue"
        " FROM branches b LEFT JOIN monitoring_charts c ON c.branch_id = b.id"
        " GROUP BY b.id ORDER BY b.code, b.id",
        {"as_of": _as_of_stamp(as_of)},
        convert=branch_summary_from_row,
    )
