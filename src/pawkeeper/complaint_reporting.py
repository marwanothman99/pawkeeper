"""Complaint ageing and summary reporting.

The SLA lists judge due instants by calendar date at ``as_of``:
a complaint received Monday morning is due its acknowledgement
Wednesday morning, so it joins the overdue list on Thursday, with
``days_overdue`` counting whole days past the due date. Summaries
keep zero rows - a branch or category with no complaints still
appears - and a period scopes the complaints counted by receipt.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import TypeVar

from pawkeeper.branches import branch_filter_id
from pawkeeper.common import fetch_limited
from pawkeeper.common_summaries import (
    count_columns,
    fetch_branch_summary,
    fetch_period_dimension,
)
from pawkeeper.complaints import (
    CATEGORIES,
    COMPLAINT_HEAD,
    COMPLAINT_TAIL,
    SEVERITIES,
    STATUSES,
)
from pawkeeper.results_complaints import (
    REPEAT_COMPLAINT_THRESHOLD,
    BranchComplaintSla,
    BranchComplaintSummary,
    CategoryComplaintSummary,
    ComplaintAssigneeWorkload,
    EscalatedComplaint,
    OverdueComplaint,
    RepeatComplaintClient,
    SeverityComplaintSummary,
    assignee_workload_from_row,
    branch_complaint_sla_from_row,
    branch_complaint_summary_from_row,
    category_complaint_summary_from_row,
    escalated_complaint_from_row,
    overdue_complaint_from_row,
    repeat_client_from_row,
    severity_complaint_summary_from_row,
)
from pawkeeper.store import Store
from pawkeeper.validation import optional_period_bounds, parse_as_of, require_bounded_int

_Row = TypeVar("_Row")

# The count block the category and severity summaries share.
_COMPLAINT_COUNTS = (
    " COUNT(c.id) AS complaints,"
    " COALESCE(SUM(c.status <> 'closed'), 0) AS open_complaints,"
    " COALESCE(SUM(c.status = 'escalated'), 0) AS escalated,"
    " COALESCE(SUM(c.status = 'closed'), 0) AS closed,"
    " COALESCE(SUM(c.goodwill_cents), 0) AS goodwill_cents"
)


def _due_list(
    store: Store,
    *,
    condition: str,
    due_column: str,
    alias: str,
    convert: Callable[[sqlite3.Row], _Row],
    as_of: str | None,
    branch: str | int | None,
    limit: int,
) -> list[_Row]:
    """One SLA ageing list: condition, due column and day count."""
    today = parse_as_of(as_of, limit=limit)
    return fetch_limited(
        store,
        COMPLAINT_HEAD + f", CAST(MAX(0, julianday(:today) - julianday(date(c.{due_column})))"
        f" AS INTEGER) AS {alias}" + COMPLAINT_TAIL + f" WHERE {condition}"
        " AND (:branch_id IS NULL OR c.branch_id = :branch_id)"
        f" ORDER BY c.{due_column}, c.id",
        {"today": today.isoformat(), "branch_id": branch_filter_id(store, branch)},
        convert,
        limit,
    )


def _ageing_list(
    condition: str,
    due_column: str,
    alias: str,
    convert: Callable[[sqlite3.Row], _Row],
    doc: str,
) -> Callable[..., list[_Row]]:
    """One named ageing list over ``_due_list``, signature and all.

    The three lists differ only in condition, due column and the
    day-count alias; the factory keeps their shared
    ``(as_of, branch, limit)`` surface in one place.
    """

    def ageing(
        store: Store,
        *,
        as_of: str | None = None,
        branch: str | int | None = None,
        limit: int = 200,
    ) -> list[_Row]:
        return _due_list(
            store,
            condition=condition,
            due_column=due_column,
            alias=alias,
            convert=convert,
            as_of=as_of,
            branch=branch,
            limit=limit,
        )

    ageing.__doc__ = doc
    return ageing


acknowledgement_overdue: Callable[..., list[OverdueComplaint]] = _ageing_list(
    "c.status = 'received' AND date(c.acknowledgement_due_at) < :today",
    "acknowledgement_due_at",
    "days_overdue",
    overdue_complaint_from_row,
    "Complaints still unacknowledged past the two-day SLA.",
)
response_overdue: Callable[..., list[OverdueComplaint]] = _ageing_list(
    "c.status NOT IN ('responded', 'closed')" " AND date(c.response_due_at) < :today",
    "response_due_at",
    "days_overdue",
    overdue_complaint_from_row,
    "Complaints with no substantive response past fourteen days.",
)
escalated_ageing: Callable[..., list[EscalatedComplaint]] = _ageing_list(
    "c.status = 'escalated'",
    "escalated_at",
    "days_escalated",
    escalated_complaint_from_row,
    "Escalated complaints, longest-escalated first.",
)


def repeat_complaint_clients(
    store: Store,
    *,
    min_count: int = REPEAT_COMPLAINT_THRESHOLD,
    branch: str | int | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    limit: int = 200,
) -> list[RepeatComplaintClient]:
    """Clients at or above ``min_count`` complaints, worst first."""
    require_bounded_int(min_count, field="min count", minimum=1, maximum=1000)
    start, end = optional_period_bounds(from_date, to_date)
    return fetch_limited(
        store,
        "SELECT o.id AS owner_id, o.full_name AS owner_name,"
        " COUNT(c.id) AS complaints,"
        " COALESCE(SUM(c.status <> 'closed'), 0) AS open_complaints,"
        " COALESCE(SUM(c.status = 'escalated'), 0) AS escalated_complaints,"
        " MAX(c.received_at) AS latest_received_at"
        " FROM complaints c JOIN owners o ON o.id = c.owner_id"
        " WHERE (:branch_id IS NULL OR c.branch_id = :branch_id)"
        " AND (:start IS NULL OR c.received_at >= :start)"
        " AND (:end IS NULL OR c.received_at < :end)"
        " GROUP BY o.id HAVING COUNT(c.id) >= :min_count"
        " ORDER BY complaints DESC, o.full_name, o.id",
        {
            "branch_id": branch_filter_id(store, branch),
            "start": start,
            "end": end,
            "min_count": min_count,
        },
        repeat_client_from_row,
        limit,
    )


def branch_complaint_summary(
    store: Store,
    *,
    as_of: str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
) -> list[BranchComplaintSummary]:
    """Every branch's complaints by status and SLA, zeroes included.

    A period scopes the complaints counted (by receipt); the
    overdue counts judge those complaints at ``as_of``.
    """
    today = parse_as_of(as_of)
    start, end = optional_period_bounds(from_date, to_date)
    counts = (
        " COUNT(c.id) AS complaints,"
        " COALESCE(SUM(c.status <> 'closed'), 0) AS open_complaints,"
        + count_columns("c", "status", tuple((status, status) for status in STATUSES))
        + " COALESCE(SUM(c.status = 'received'"
        " AND date(c.acknowledgement_due_at) < :today), 0)"
        " AS acknowledgement_overdue,"
        " COALESCE(SUM(c.status NOT IN ('responded', 'closed')"
        " AND date(c.response_due_at) < :today), 0) AS response_overdue,"
        " COALESCE(SUM(c.goodwill_cents), 0) AS goodwill_cents"
    )
    return fetch_branch_summary(
        store,
        counts,
        " LEFT JOIN complaints c ON c.branch_id = br.id"
        " AND (:start IS NULL OR c.received_at >= :start)"
        " AND (:end IS NULL OR c.received_at < :end)",
        {"today": today.isoformat(), "start": start, "end": end},
        branch_complaint_summary_from_row,
    )


def _complaint_dimension(
    store: Store,
    values: tuple[str, ...],
    column: str,
    convert: Callable[[sqlite3.Row], _Row],
    branch: str | int | None,
    from_date: str | None,
    to_date: str | None,
) -> list[_Row]:
    return fetch_period_dimension(
        store,
        values,
        column,
        _COMPLAINT_COUNTS,
        table="complaints",
        alias="c",
        time_column="received_at",
        convert=convert,
        branch=branch,
        from_date=from_date,
        to_date=to_date,
    )


def category_complaint_summary(
    store: Store,
    *,
    branch: str | int | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
) -> list[CategoryComplaintSummary]:
    """Complaints per category, zeroes included, in category order."""
    return _complaint_dimension(
        store,
        CATEGORIES,
        "category",
        category_complaint_summary_from_row,
        branch,
        from_date,
        to_date,
    )


def severity_complaint_summary(
    store: Store,
    *,
    branch: str | int | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
) -> list[SeverityComplaintSummary]:
    """Complaints per severity, zeroes included, mildest first."""
    return _complaint_dimension(
        store,
        SEVERITIES,
        "severity",
        severity_complaint_summary_from_row,
        branch,
        from_date,
        to_date,
    )


def complaint_sla_summary(
    store: Store,
    *,
    from_date: str | None = None,
    to_date: str | None = None,
) -> list[BranchComplaintSla]:
    """Acknowledgement and response SLA performance per branch.

    Percentages judge only complaints that reached the stamp: an
    unacknowledged complaint is overdue work, not a missed SLA
    percentage, so it stays out of both numerator and denominator
    until somebody acknowledges it. Averages run from receipt to
    the stamp; a branch with no stamped complaints reports ``None``
    rather than a flattering zero. Escalations count every
    complaint that ever escalated, including ones since resolved,
    because the escalation rate measures first-line handling.
    """
    start, end = optional_period_bounds(from_date, to_date)
    counts = (
        " COUNT(c.id) AS complaints,"
        " COALESCE(SUM(c.acknowledged_at IS NOT NULL), 0) AS acknowledged,"
        " COALESCE(SUM(c.acknowledged_at IS NOT NULL"
        " AND c.acknowledged_at <= c.acknowledgement_due_at), 0)"
        " AS acknowledged_within_sla,"
        " CASE WHEN SUM(c.acknowledged_at IS NOT NULL) > 0 THEN ROUND("
        "100.0 * SUM(c.acknowledged_at <= c.acknowledgement_due_at)"
        " / SUM(c.acknowledged_at IS NOT NULL), 1) END"
        " AS acknowledgement_sla_pct,"
        " ROUND(AVG(CASE WHEN c.acknowledged_at IS NOT NULL THEN"
        " (julianday(c.acknowledged_at) - julianday(c.received_at)) * 24"
        " END), 1) AS avg_acknowledgement_hours,"
        " COALESCE(SUM(c.responded_at IS NOT NULL), 0) AS responded,"
        " COALESCE(SUM(c.responded_at IS NOT NULL"
        " AND c.responded_at <= c.response_due_at), 0)"
        " AS responded_within_sla,"
        " CASE WHEN SUM(c.responded_at IS NOT NULL) > 0 THEN ROUND("
        "100.0 * SUM(c.responded_at <= c.response_due_at)"
        " / SUM(c.responded_at IS NOT NULL), 1) END AS response_sla_pct,"
        " ROUND(AVG(CASE WHEN c.responded_at IS NOT NULL THEN"
        " julianday(c.responded_at) - julianday(c.received_at) END), 1)"
        " AS avg_response_days,"
        " COALESCE(SUM(c.escalated_at IS NOT NULL), 0) AS ever_escalated,"
        " CASE WHEN COUNT(c.id) > 0 THEN ROUND("
        "100.0 * SUM(c.escalated_at IS NOT NULL) / COUNT(c.id), 1) END"
        " AS escalation_pct,"
        " COALESCE(SUM(c.status = 'closed'), 0) AS closed,"
        " COALESCE(SUM(c.goodwill_cents), 0) AS goodwill_cents,"
        " CASE WHEN SUM(c.status = 'closed') > 0 THEN CAST(ROUND("
        "1.0 * SUM(c.goodwill_cents) / SUM(c.status = 'closed'))"
        " AS INTEGER) END AS avg_goodwill_cents_per_closed"
    )
    return fetch_branch_summary(
        store,
        counts,
        " LEFT JOIN complaints c ON c.branch_id = br.id"
        " AND (:start IS NULL OR c.received_at >= :start)"
        " AND (:end IS NULL OR c.received_at < :end)",
        {"start": start, "end": end},
        branch_complaint_sla_from_row,
    )


def complaint_assignee_workload(
    store: Store,
    *,
    as_of: str | None = None,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[ComplaintAssigneeWorkload]:
    """Open complaint load per assignee, heaviest first.

    Only staff who hold at least one complaint appear - an empty
    row per employee would bury the people actually carrying cases.
    Overdue counts judge the assignee's open complaints at
    ``as_of`` by the same calendar-date rule as the ageing lists,
    and the oldest open receipt shows whose queue has waited
    longest, which is where a manager reassigns first.
    """
    today = parse_as_of(as_of, limit=limit)
    return fetch_limited(
        store,
        "SELECT s.id AS staff_id, s.full_name AS staff_name,"
        " COUNT(c.id) AS assigned,"
        " COALESCE(SUM(c.status <> 'closed'), 0) AS open_complaints,"
        " COALESCE(SUM(c.status = 'escalated'), 0) AS escalated,"
        " COALESCE(SUM(c.status = 'received'"
        " AND date(c.acknowledgement_due_at) < :today), 0)"
        " AS acknowledgement_overdue,"
        " COALESCE(SUM(c.status NOT IN ('responded', 'closed')"
        " AND date(c.response_due_at) < :today), 0) AS response_overdue,"
        " COALESCE(SUM(c.status = 'closed'), 0) AS closed,"
        " COALESCE(SUM(c.goodwill_cents), 0) AS goodwill_cents,"
        " MIN(CASE WHEN c.status <> 'closed' THEN c.received_at END)"
        " AS oldest_open_received_at,"
        " ROUND(AVG(CASE WHEN c.responded_at IS NOT NULL THEN"
        " julianday(c.responded_at) - julianday(c.received_at) END), 1)"
        " AS avg_response_days"
        " FROM complaints c JOIN staff s ON s.id = c.assigned_to"
        " WHERE (:branch_id IS NULL OR c.branch_id = :branch_id)"
        " GROUP BY s.id"
        " ORDER BY open_complaints DESC, response_overdue DESC,"
        " s.full_name, s.id",
        {"today": today.isoformat(), "branch_id": branch_filter_id(store, branch)},
        assignee_workload_from_row,
        limit,
    )
