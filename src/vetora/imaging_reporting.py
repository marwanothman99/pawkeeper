"""Imaging reporting: turnaround, overdue waits, summaries.

Turnaround is judged per modality over an optional period (by when
the study was requested, optionally at one branch): request ->
performed and performed -> reported averages and medians, computed
in SQL - the median by a window-function rank over each modality's
durations, never by loading studies into Python - with a zero row
for every modality. The unreported-overdue list is performed
studies still awaiting a report past the window (two days by
default); the critical-uncommunicated list is every critical
report nobody has been told about yet, oldest first, however
recent. Modality and branch summaries count studies by status
with critical, unreported and fee totals, zero rows included,
over an optional period judged by the request.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import TypeVar, cast

from vetora.branches import branch_filter_id
from vetora.common import (
    count_columns,
    dimension_rows,
    fetch_limited,
    fetch_overdue,
    fetch_results,
    with_days_overdue,
    without_working_column,
)
from vetora.imaging import MODALITIES, STATUSES, STUDY_SELECT
from vetora.results_imaging import (
    BranchImagingSummary,
    CriticalUncommunicated,
    ImagingTurnaround,
    ModalityImagingSummary,
    OverdueImagingStudy,
    branch_summary_from_row,
    modality_summary_from_row,
    study_from_row,
    turnaround_from_row,
)
from vetora.store import Store
from vetora.validation import optional_period_bounds, parse_as_of, require_bounded_int

MAX_OVERDUE_DAYS = 365
_Summary = TypeVar("_Summary")
_PERIOD = "(:start IS NULL OR (s.requested_at >= :start AND s.requested_at < :end))"
# The status counts both summaries present, over alias ``s``.
_STATUS_COUNTS = count_columns("s", "status", tuple((status, status) for status in STATUSES))
_TAIL_COUNTS = (
    " COALESCE(SUM(r.critical), 0) AS critical_reports,"
    " COALESCE(SUM(s.status = 'performed'), 0) AS unreported,"
    " COALESCE(SUM(s.fee_cents), 0) AS fees_cents"
)


def unreported_overdue(
    store: Store, *, as_of: str | None = None, days: int = 2, limit: int = 200
) -> list[OverdueImagingStudy]:
    """Performed studies awaiting a report past the window, oldest first."""
    require_bounded_int(days, field="days", minimum=0, maximum=MAX_OVERDUE_DAYS)
    rows = fetch_overdue(
        store,
        # STUDY_SELECT is a closed literal from vetora.imaging.
        "SELECT c.*, date(substr(c.performed_at, 1, 10),"  # noqa: S608
        " '+' || :days || ' days') AS due_on FROM (" + STUDY_SELECT + ") c"
        " WHERE c.status = 'performed' AND due_on < :today"
        " ORDER BY c.performed_at, c.id",
        {"days": days},
        study_from_row,
        as_of=as_of,
        limit=limit,
        due_field="due_on",
        field="due on",
    )
    return cast(list[OverdueImagingStudy], without_working_column(rows, "due_on"))


def critical_uncommunicated(
    store: Store, *, as_of: str | None = None, limit: int = 200
) -> list[CriticalUncommunicated]:
    """Critical reports not yet communicated, oldest report first."""
    today = parse_as_of(as_of, limit=limit)
    rows = fetch_limited(
        store,
        # STUDY_SELECT is a closed literal from vetora.imaging.
        "SELECT c.*, r.reporter_id, st.full_name AS reporter_name,"  # noqa: S608
        " r.findings, r.impression, substr(r.reported_at, 1, 10) AS reported_on"
        " FROM (" + STUDY_SELECT + ") c"
        " JOIN imaging_reports r ON r.study_id = c.id"
        " JOIN staff st ON st.id = r.reporter_id"
        " WHERE r.critical = 1 AND r.critical_communicated_at IS NULL"
        " AND substr(r.reported_at, 1, 10) <= :today"
        " ORDER BY r.reported_at, c.id",
        {"today": today.isoformat()},
        study_from_row,
        limit,
    )
    enriched = with_days_overdue(rows, today, due_field="reported_on", field="reported on")
    return cast(list[CriticalUncommunicated], without_working_column(enriched, "reported_on"))


def turnaround(
    store: Store,
    *,
    branch: str | int | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
) -> list[ImagingTurnaround]:
    """Request/performed/report turnaround minutes per modality."""
    start, end = optional_period_bounds(from_date, to_date)
    branch_id = branch_filter_id(store, branch)
    scope = "(:branch IS NULL OR s.branch_id = :branch) AND " + _PERIOD
    return fetch_results(
        store,
        # Modality literals are the closed MODALITIES tuple, never input.
        "WITH durations AS ("  # noqa: S608
        " SELECT s.modality, 'performed' AS kind,"
        "  (julianday(s.performed_at) - julianday(s.requested_at)) * 1440 AS minutes"
        "  FROM imaging_studies s WHERE s.performed_at IS NOT NULL AND " + scope + " UNION ALL"
        " SELECT s.modality, 'reported',"
        "  (julianday(r.reported_at) - julianday(s.performed_at)) * 1440"
        "  FROM imaging_studies s JOIN imaging_reports r ON r.study_id = s.id"
        "  WHERE " + scope + "), ranked AS ("
        " SELECT modality, kind, minutes,"
        "  ROW_NUMBER() OVER (PARTITION BY modality, kind ORDER BY minutes) AS rn,"
        "  COUNT(*) OVER (PARTITION BY modality, kind) AS n FROM durations"
        "), medians AS ("
        " SELECT modality,"
        "  MAX(CASE WHEN kind = 'performed' THEN median END) AS performed_median,"
        "  MAX(CASE WHEN kind = 'reported' THEN median END) AS reported_median"
        " FROM (SELECT modality, kind, AVG(minutes) AS median FROM ranked"
        "       WHERE rn IN ((n + 1) / 2, (n + 2) / 2) GROUP BY modality, kind)"
        " GROUP BY modality"
        "), totals AS ("
        " SELECT s.modality, COUNT(*) AS studies,"
        "  COUNT(s.performed_at) AS performed, COUNT(r.id) AS reported,"
        "  AVG((julianday(s.performed_at) - julianday(s.requested_at)) * 1440)"
        "   AS avg_performed,"
        "  AVG((julianday(r.reported_at) - julianday(s.performed_at)) * 1440)"
        "   AS avg_reported"
        " FROM imaging_studies s LEFT JOIN imaging_reports r ON r.study_id = s.id"
        " WHERE " + scope + " GROUP BY s.modality"  # noqa: S608
        ")"
        " SELECT m.modality, COALESCE(t.studies, 0) AS studies,"
        " COALESCE(t.performed, 0) AS performed,"
        " COALESCE(t.reported, 0) AS reported,"
        " ROUND(t.avg_performed, 1) AS avg_request_to_performed_minutes,"
        " ROUND(md.performed_median, 1) AS median_request_to_performed_minutes,"
        " ROUND(t.avg_reported, 1) AS avg_performed_to_reported_minutes,"
        " ROUND(md.reported_median, 1) AS median_performed_to_reported_minutes"
        f" FROM ({dimension_rows(MODALITIES, 'modality')}) m"
        " LEFT JOIN totals t ON t.modality = m.modality"
        " LEFT JOIN medians md ON md.modality = m.modality"
        " ORDER BY m.ord",
        {"branch": branch_id, "start": start, "end": end},
        convert=turnaround_from_row,
    )


def _summary(
    store: Store,
    *,
    head: str,
    join: str,
    group: str,
    convert: Callable[[sqlite3.Row], _Summary],
    from_date: str | None,
    to_date: str | None,
) -> list[_Summary]:
    """One zero-row summary: head counts, status counts, tail counts.

    Head, join and group are closed literals from the two callers;
    the period filter and report join are the shared shape.
    """
    start, end = optional_period_bounds(from_date, to_date)
    return fetch_results(
        store,
        head
        + _STATUS_COUNTS
        + _TAIL_COUNTS
        + join
        + _PERIOD
        + " LEFT JOIN imaging_reports r ON r.study_id = s.id"
        + group,
        {"start": start, "end": end},
        convert=convert,
    )


def modality_summary(
    store: Store, *, from_date: str | None = None, to_date: str | None = None
) -> list[ModalityImagingSummary]:
    """Studies per modality, zero rows included, in modality order."""
    # Modality literals are the closed MODALITIES tuple, never input.
    return _summary(
        store,
        head="SELECT m.modality, COUNT(s.id) AS studies,",
        join=f" FROM ({dimension_rows(MODALITIES, 'modality')}) m"
        " LEFT JOIN imaging_studies s ON s.modality = m.modality AND ",
        group=" GROUP BY m.modality ORDER BY m.ord",
        convert=modality_summary_from_row,
        from_date=from_date,
        to_date=to_date,
    )


def branch_summary(
    store: Store, *, from_date: str | None = None, to_date: str | None = None
) -> list[BranchImagingSummary]:
    """Studies per branch, main branch first, zeroes included."""
    return _summary(
        store,
        head="SELECT b.id AS branch_id, b.code AS branch_code,"
        " b.name AS branch_name, COUNT(s.id) AS studies,",
        join=" FROM branches b" " LEFT JOIN imaging_studies s ON s.branch_id = b.id AND ",
        group=" GROUP BY b.id ORDER BY b.is_main DESC, b.code, b.id",
        convert=branch_summary_from_row,
        from_date=from_date,
        to_date=to_date,
    )
