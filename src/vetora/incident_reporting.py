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

from vetora.branches import branch_filter_id
from vetora.common import fetch_limited
from vetora.common_summaries import (
    count_columns,
    fetch_branch_summary,
    fetch_period_dimension,
)
from vetora.incidents import HARM_LEVELS, INCIDENT_SELECT, INCIDENT_TYPES
from vetora.results_complaints import (
    BranchIncidentSummary,
    HarmIncidentSummary,
    OverdueIncidentAction,
    TypeIncidentSummary,
    UnreviewedIncident,
    branch_incident_summary_from_row,
    harm_summary_from_row,
    overdue_action_from_row,
    type_summary_from_row,
    unreviewed_incident_from_row,
)
from vetora.store import Store
from vetora.validation import parse_as_of, require_bounded_int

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
        # INCIDENT_SELECT is a closed literal from vetora.incidents;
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
