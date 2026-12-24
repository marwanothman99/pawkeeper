"""Incident ageing and summary reporting.

Overdue actions and unreviewed incidents judge by calendar date
at ``as_of`` with whole days counted in SQL. The harm summary
lists every harm level in severity order, zeroes included, so a
quiet level is visible rather than absent; the branch summary
counts severe harm, stale unreviewed incidents and overdue
actions per branch, zeroes included.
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
from pawkeeper.incidents import HARM_LEVELS, INCIDENT_SELECT, INCIDENT_TYPES
from pawkeeper.results_complaints import (
    BranchIncidentReviewTimeliness,
    BranchIncidentSummary,
    HarmIncidentSummary,
    IncidentActionOwnerWorkload,
    OverdueIncidentAction,
    TypeIncidentSummary,
    UnreviewedIncident,
    action_owner_workload_from_row,
    branch_incident_summary_from_row,
    harm_summary_from_row,
    overdue_action_from_row,
    review_timeliness_from_row,
    type_summary_from_row,
    unreviewed_incident_from_row,
)
from pawkeeper.store import Store
from pawkeeper.validation import optional_period_bounds, parse_as_of, require_bounded_int

# An open incident older than this many days is stale for review;
# the quality check for severe harm uses the same threshold.
UNREVIEWED_STALE_DAYS = 7

_Summary = TypeVar("_Summary")


def overdue_incident_actions(
    store: Store,
    *,
    as_of: str | None = None,
    branch: str | int | None = None,
    owner_staff_id: int | None = None,
    limit: int = 200,
) -> list[OverdueIncidentAction]:
    """Incomplete corrective actions past their due date."""
    today = parse_as_of(as_of, limit=limit)
    return fetch_limited(
        store,
        "SELECT act.id, act.incident_id, i.incident_type, i.harm_level,"
        " act.action, act.owner_staff_id, s.full_name AS owner_name,"
        " i.branch_id, b.code AS branch_code, act.due_on, act.completed_on,"
        " 'open' AS status,"
        " CAST(julianday(:today) - julianday(act.due_on) AS INTEGER)"
        " AS days_overdue, act.created_by, act.created_at"
        " FROM incident_actions act"
        " JOIN incident_reports i ON i.id = act.incident_id"
        " JOIN branches b ON b.id = i.branch_id"
        " JOIN staff s ON s.id = act.owner_staff_id"
        " WHERE act.completed_on IS NULL AND act.due_on < :today"
        " AND (:branch_id IS NULL OR i.branch_id = :branch_id)"
        " AND (:owner_staff_id IS NULL OR act.owner_staff_id = :owner_staff_id)"
        " ORDER BY act.due_on, act.id",
        {
            "today": today.isoformat(),
            "branch_id": branch_filter_id(store, branch),
            "owner_staff_id": owner_staff_id,
        },
        overdue_action_from_row,
        limit,
    )


def unreviewed_incidents(
    store: Store,
    *,
    min_days: int = UNREVIEWED_STALE_DAYS,
    as_of: str | None = None,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[UnreviewedIncident]:
    """Open incidents waiting at least ``min_days`` for review."""
    require_bounded_int(min_days, field="min days", minimum=0, maximum=3650)
    today = parse_as_of(as_of, limit=limit)
    return fetch_limited(
        store,
        # INCIDENT_SELECT is a closed literal from pawkeeper.incidents;
        # the ageing column is appended as a derived table.
        "SELECT inc.*, CAST(julianday(:today) - julianday(date(inc.occurred_at))"  # noqa: S608
        " AS INTEGER) AS days_open FROM (" + INCIDENT_SELECT + ") inc"
        " WHERE inc.status = 'open'"
        " AND date(inc.occurred_at) <= date(:today, '-' || :min_days || ' days')"
        " AND (:branch_id IS NULL OR inc.branch_id = :branch_id)"
        " ORDER BY inc.occurred_at, inc.id",
        {
            "today": today.isoformat(),
            "min_days": min_days,
            "branch_id": branch_filter_id(store, branch),
        },
        unreviewed_incident_from_row,
        limit,
    )


# The count block the harm and type summaries share.
_INCIDENT_COUNTS = (
    " COUNT(i.id) AS incidents,"
    + count_columns(
        "i",
        "status",
        (
            ("open", "open_incidents"),
            ("reviewed", "reviewed"),
            ("actions_complete", "actions_complete"),
        ),
    )
    + " COUNT(DISTINCT i.branch_id) AS branches"
)


def _incident_dimension(
    store: Store,
    values: tuple[str, ...],
    column: str,
    convert: Callable[[sqlite3.Row], _Summary],
    branch: str | int | None,
    from_date: str | None,
    to_date: str | None,
) -> list[_Summary]:
    return fetch_period_dimension(
        store,
        values,
        column,
        _INCIDENT_COUNTS,
        table="incident_reports",
        alias="i",
        time_column="occurred_at",
        convert=convert,
        branch=branch,
        from_date=from_date,
        to_date=to_date,
    )


def harm_incident_summary(
    store: Store,
    *,
    branch: str | int | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
) -> list[HarmIncidentSummary]:
    """Incidents per harm level, zeroes included, severity order."""
    return _incident_dimension(
        store,
        HARM_LEVELS,
        "harm_level",
        harm_summary_from_row,
        branch,
        from_date,
        to_date,
    )


def type_incident_summary(
    store: Store,
    *,
    branch: str | int | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
) -> list[TypeIncidentSummary]:
    """Incidents per type, zeroes included, in type order."""
    return _incident_dimension(
        store,
        INCIDENT_TYPES,
        "incident_type",
        type_summary_from_row,
        branch,
        from_date,
        to_date,
    )


def branch_incident_summary(
    store: Store, *, as_of: str | None = None
) -> list[BranchIncidentSummary]:
    """Incidents, severe harm and stale work per branch, zeroes in."""
    today = parse_as_of(as_of)
    return fetch_branch_summary(
        store,
        " COUNT(i.id) AS incidents,"
        " COALESCE(SUM(i.status = 'open'), 0) AS open_incidents,"
        " COALESCE(SUM(i.harm_level IN ('severe', 'death')), 0)"
        " AS severe_or_death,"
        " COALESCE(SUM(i.status = 'open'"
        " AND date(i.occurred_at) < date(:today, '-7 days')), 0)"
        " AS unreviewed_over_7_days,"
        " (SELECT COUNT(*) FROM incident_actions act"
        "  JOIN incident_reports ai ON ai.id = act.incident_id"
        "  WHERE ai.branch_id = br.id AND act.completed_on IS NULL"
        "  AND act.due_on < :today) AS overdue_actions",
        " LEFT JOIN incident_reports i ON i.branch_id = br.id",
        {"today": today.isoformat()},
        branch_incident_summary_from_row,
    )


def incident_action_owner_workload(
    store: Store,
    *,
    as_of: str | None = None,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[IncidentActionOwnerWorkload]:
    """Corrective-action load per owner, most overdue first.

    On-time percentage judges completed actions only; the average
    completion offset is signed, so a negative value means the
    owner habitually finishes early and a positive one that
    deadlines slip. ``next_due_on`` is the owner's nearest open
    deadline, the date a review meeting asks about first.
    """
    today = parse_as_of(as_of, limit=limit)
    return fetch_limited(
        store,
        "SELECT s.id AS staff_id, s.full_name AS staff_name,"
        " COUNT(act.id) AS actions,"
        " COALESCE(SUM(act.completed_on IS NULL), 0) AS open_actions,"
        " COALESCE(SUM(act.completed_on IS NULL AND act.due_on < :today), 0)"
        " AS overdue_actions,"
        " COALESCE(SUM(act.completed_on IS NOT NULL), 0) AS completed,"
        " COALESCE(SUM(act.completed_on > act.due_on), 0) AS completed_late,"
        " CASE WHEN SUM(act.completed_on IS NOT NULL) > 0 THEN ROUND("
        "100.0 * SUM(act.completed_on <= act.due_on)"
        " / SUM(act.completed_on IS NOT NULL), 1) END AS on_time_pct,"
        " ROUND(AVG(CASE WHEN act.completed_on IS NOT NULL THEN"
        " julianday(act.completed_on) - julianday(act.due_on) END), 1)"
        " AS avg_completion_offset_days,"
        " MIN(CASE WHEN act.completed_on IS NULL THEN act.due_on END)"
        " AS next_due_on"
        " FROM incident_actions act"
        " JOIN incident_reports i ON i.id = act.incident_id"
        " JOIN staff s ON s.id = act.owner_staff_id"
        " WHERE (:branch_id IS NULL OR i.branch_id = :branch_id)"
        " GROUP BY s.id"
        " ORDER BY overdue_actions DESC, open_actions DESC, s.full_name, s.id",
        {"today": today.isoformat(), "branch_id": branch_filter_id(store, branch)},
        action_owner_workload_from_row,
        limit,
    )


def incident_review_timeliness(
    store: Store,
    *,
    from_date: str | None = None,
    to_date: str | None = None,
) -> list[BranchIncidentReviewTimeliness]:
    """How promptly each branch reviews incidents, zeroes included.

    The seven-day window matches the stale-review threshold the
    ageing list and quality check use, so the percentage here is
    the complement of that warning. Severe harm (severe and death)
    is broken out because a branch can review trivia promptly
    while its serious incidents wait; the oldest unreviewed
    occurrence names the tail the averages hide.
    """
    start, end = optional_period_bounds(from_date, to_date)
    counts = (
        " COUNT(i.id) AS incidents,"
        " COALESCE(SUM(i.reviewed_at IS NOT NULL), 0) AS reviewed,"
        " COALESCE(SUM(i.reviewed_at IS NOT NULL AND"
        " julianday(i.reviewed_at) - julianday(i.occurred_at) <= 7), 0)"
        " AS reviewed_within_7d,"
        " CASE WHEN SUM(i.reviewed_at IS NOT NULL) > 0 THEN ROUND("
        "100.0 * SUM(julianday(i.reviewed_at) - julianday(i.occurred_at) <= 7)"
        " / SUM(i.reviewed_at IS NOT NULL), 1) END AS within_7d_pct,"
        " ROUND(AVG(CASE WHEN i.reviewed_at IS NOT NULL THEN"
        " julianday(i.reviewed_at) - julianday(i.occurred_at) END), 1)"
        " AS avg_review_days,"
        " COALESCE(SUM(i.harm_level IN ('severe', 'death')), 0)"
        " AS severe_incidents,"
        " COALESCE(SUM(i.harm_level IN ('severe', 'death')"
        " AND i.reviewed_at IS NOT NULL), 0) AS severe_reviewed,"
        " ROUND(AVG(CASE WHEN i.harm_level IN ('severe', 'death')"
        " AND i.reviewed_at IS NOT NULL THEN"
        " julianday(i.reviewed_at) - julianday(i.occurred_at) END), 1)"
        " AS severe_avg_review_days,"
        " MIN(CASE WHEN i.status = 'open' THEN i.occurred_at END)"
        " AS oldest_unreviewed_at"
    )
    return fetch_branch_summary(
        store,
        counts,
        " LEFT JOIN incident_reports i ON i.branch_id = br.id"
        " AND (:start IS NULL OR i.occurred_at >= :start)"
        " AND (:end IS NULL OR i.occurred_at < :end)",
        {"start": start, "end": end},
        review_timeliness_from_row,
    )
