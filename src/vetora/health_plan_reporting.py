"""Health plan reporting: summaries, renewals due and revenue.

Summaries keep zero rows - a plan nobody has bought and a branch
that has sold nothing both appear with zeroes, because a summary
that only names sellers hides exactly the plans and branches a
manager is asking about. Enrolment status counts are judged at
``as_of`` (``completed`` derived from the term end, as everywhere),
arrears are unpaid instalments due before ``as_of`` on open
enrolments, and revenue separates what fell due in the period
from what was actually collected in it: a subscription business
that only reports collections cannot see its arrears building.
"""

from __future__ import annotations

from typing import Any

from vetora.branches import branch_filter_id
from vetora.common import fetch_limited, fetch_results
from vetora.errors import ValidationError
from vetora.health_plan_enrolments import ENROLMENT_SELECT
from vetora.results_health_plans import (
    BranchPlanSummary,
    HealthPlanSummary,
    PlanRevenueRow,
    RenewalDueEnrolment,
    branch_plan_summary_from_row,
    health_plan_summary_from_row,
    plan_revenue_from_row,
    renewal_due_from_row,
)
from vetora.store import Store
from vetora.validation import parse_as_of, parse_date, require_bounded_int

# Per-enrolment money aggregates first, so joining payments and
# usage to enrolments can never multiply an enrolment's figures.
_ENROLMENT_AGG = (
    "WITH enrolment_agg AS ("
    " SELECT e.id AS enrolment_id,"
    " COALESCE(SUM(pay.amount_cents), 0) AS due_cents,"
    " COALESCE(SUM(CASE WHEN pay.paid_on IS NOT NULL"
    "              THEN pay.amount_cents END), 0) AS collected_cents,"
    " COALESCE(SUM(CASE WHEN pay.paid_on IS NULL AND pay.due_on < :today"
    "              AND e.status IN ('active', 'paused')"
    "              THEN pay.amount_cents END), 0) AS arrears_cents,"
    " COALESCE(SUM(pay.paid_on IS NULL AND pay.due_on < :today"
    "              AND e.status IN ('active', 'paused')), 0)"
    " AS arrears_payments,"
    " (SELECT COUNT(*) FROM plan_entitlement_usage u"
    "  WHERE u.enrolment_id = e.id) AS usage_records"
    " FROM plan_enrolments e"
    " LEFT JOIN plan_payments pay ON pay.enrolment_id = e.id"
    " GROUP BY e.id)"
)

_COUNTS = (
    " COUNT(e.id) AS enrolments,"
    " COALESCE(SUM(e.status = 'active' AND e.ends_on >= :today), 0)"
    " AS active_enrolments,"
    " COALESCE(SUM(e.status = 'paused' AND e.ends_on >= :today), 0)"
    " AS paused_enrolments,"
    " COALESCE(SUM(e.status = 'cancelled'), 0) AS cancelled_enrolments,"
    " COALESCE(SUM(e.status = 'completed'"
    "              OR (e.status IN ('active', 'paused')"
    "                  AND e.ends_on < :today)), 0) AS completed_enrolments,"
    " COUNT(DISTINCT e.animal_id) AS animals,"
    " COALESCE(SUM(agg.due_cents), 0) AS due_cents,"
    " COALESCE(SUM(agg.collected_cents), 0) AS collected_cents,"
    " COALESCE(SUM(agg.arrears_cents), 0) AS arrears_cents,"
    " COALESCE(SUM(agg.arrears_payments), 0) AS arrears_payments,"
    " COALESCE(SUM(agg.usage_records), 0) AS usage_records"
)


def health_plan_summary(
    store: Store, *, as_of: str | None = None, branch: str | int | None = None
) -> list[HealthPlanSummary]:
    """Every plan's enrolments and money, zeroes included.

    A branch filter keeps network-wide plans and counts only that
    branch's enrolments against them.
    """
    today = parse_as_of(as_of)
    return fetch_results(
        store,
        _ENROLMENT_AGG  # noqa: S608 - closed literal fragments
        + " SELECT p.id AS plan_id, p.code AS plan_code, p.name AS plan_name,"
        " p.branch_id, b.code AS branch_code, p.active,"
        + _COUNTS
        + " FROM health_plans p LEFT JOIN branches b ON b.id = p.branch_id"
        " LEFT JOIN plan_enrolments e ON e.plan_id = p.id"
        " AND (:branch_id IS NULL OR e.branch_id = :branch_id)"
        " LEFT JOIN enrolment_agg agg ON agg.enrolment_id = e.id"
        " WHERE (:branch_id IS NULL OR p.branch_id IS NULL"
        "        OR p.branch_id = :branch_id)"
        " GROUP BY p.id ORDER BY p.code, p.id",
        {"today": today.isoformat(), "branch_id": branch_filter_id(store, branch)},
        convert=health_plan_summary_from_row,
    )


def branch_plan_summary(store: Store, *, as_of: str | None = None) -> list[BranchPlanSummary]:
    """Every branch's health plan enrolments and money, zeroes included."""
    today = parse_as_of(as_of)
    return fetch_results(
        store,
        _ENROLMENT_AGG  # noqa: S608 - closed literal fragments
        + " SELECT br.id AS branch_id, br.code AS branch_code,"
        + _COUNTS
        + " FROM branches br"
        " LEFT JOIN plan_enrolments e ON e.branch_id = br.id"
        " LEFT JOIN enrolment_agg agg ON agg.enrolment_id = e.id"
        " GROUP BY br.id ORDER BY br.code, br.id",
        {"today": today.isoformat()},
        convert=branch_plan_summary_from_row,
    )


def renewal_due(
    store: Store,
    *,
    within_days: int = 30,
    as_of: str | None = None,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[RenewalDueEnrolment]:
    """Open enrolments ending within the window, soonest first.

    Terms that already ended without a renewal stay on the list
    with negative ``days_until_end``: the renewal backlog is the
    point of the report, so it does not silently expire.
    """
    require_bounded_int(within_days, field="within days", minimum=0, maximum=3650)
    today = parse_as_of(as_of, limit=limit)
    rows = fetch_limited(
        store,
        ENROLMENT_SELECT + " WHERE e.status IN ('active', 'paused')"
        " AND e.ends_on <= date(:today, '+' || :within_days || ' days')"
        " AND (:branch_id IS NULL OR e.branch_id = :branch_id)"
        " ORDER BY e.ends_on, e.id",
        {
            "today": today.isoformat(),
            "within_days": within_days,
            "branch_id": branch_filter_id(store, branch),
        },
        renewal_due_from_row,
        limit,
    )
    result: list[RenewalDueEnrolment] = []
    for row in rows:
        ends = parse_date(row["ends_on"], field="ends on")
        enriched: dict[str, Any] = {**row, "days_until_end": (ends - today).days}
        result.append(enriched)  # type: ignore[arg-type]
    return result


def plan_revenue(
    store: Store, *, from_date: str, to_date: str, branch: str | int | None = None
) -> list[PlanRevenueRow]:
    """Due versus collected per branch over a period, zeroes included."""
    start = parse_date(from_date, field="from date")
    end = parse_date(to_date, field="to date")
    if end < start:
        raise ValidationError("to date must not be before from date")
    if (end - start).days + 1 > 366:
        raise ValidationError("reporting period must be at most 366 days")
    return fetch_results(
        store,
        "WITH due_agg AS ("
        " SELECT e.branch_id, COUNT(*) AS payments_due,"
        " SUM(pay.amount_cents) AS due_cents FROM plan_payments pay"
        " JOIN plan_enrolments e ON e.id = pay.enrolment_id"
        " WHERE pay.due_on BETWEEN :from_date AND :to_date"
        " GROUP BY e.branch_id),"
        " collected_agg AS ("
        " SELECT e.branch_id, COUNT(*) AS payments_collected,"
        " SUM(pay.amount_cents) AS collected_cents FROM plan_payments pay"
        " JOIN plan_enrolments e ON e.id = pay.enrolment_id"
        " WHERE pay.paid_on BETWEEN :from_date AND :to_date"
        " GROUP BY e.branch_id),"
        " started_agg AS ("
        " SELECT branch_id, COUNT(*) AS enrolments_started"
        " FROM plan_enrolments"
        " WHERE started_on BETWEEN :from_date AND :to_date"
        " GROUP BY branch_id)"
        " SELECT br.id AS branch_id, br.code AS branch_code,"
        ' :from_date AS "from", :to_date AS "to",'
        " COALESCE(s.enrolments_started, 0) AS enrolments_started,"
        " COALESCE(d.payments_due, 0) AS payments_due,"
        " COALESCE(d.due_cents, 0) AS due_cents,"
        " COALESCE(c.payments_collected, 0) AS payments_collected,"
        " COALESCE(c.collected_cents, 0) AS collected_cents"
        " FROM branches br"
        " LEFT JOIN due_agg d ON d.branch_id = br.id"
        " LEFT JOIN collected_agg c ON c.branch_id = br.id"
        " LEFT JOIN started_agg s ON s.branch_id = br.id"
        " WHERE (:branch_id IS NULL OR br.id = :branch_id)"
        " ORDER BY br.code, br.id",
        {
            "from_date": start.isoformat(),
            "to_date": end.isoformat(),
            "branch_id": branch_filter_id(store, branch),
        },
        convert=plan_revenue_from_row,
    )
