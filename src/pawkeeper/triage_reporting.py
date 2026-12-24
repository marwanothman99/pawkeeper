"""Triage reporting: reassessment-overdue waits and category summary.

An undispositioned assessment is overdue for reassessment once its
category target minutes have passed since it was assessed; the due
instant and whole minutes overdue are computed in SQL from the same
target table the result shape presents, bound as parameters rather
than restated as literals. The category summary counts every
category - zeroes included - with its disposition split and the
average minutes from assessment to disposition over an optional
period judged by when the animal was assessed.
"""

from __future__ import annotations

import json
from typing import cast

from pawkeeper.branches import branch_filter_id
from pawkeeper.common import fetch_limited, now_iso
from pawkeeper.common_summaries import count_columns, dimension_rows, fetch_dimension_summary
from pawkeeper.results_triage import (
    REASSESSMENT_TARGET_MINUTES,
    OverdueTriageAssessment,
    TriageCategorySummary,
    assessment_from_row,
    category_summary_from_row,
)
from pawkeeper.store import Store
from pawkeeper.triage import ASSESSMENT_SELECT
from pawkeeper.validation import format_instant, optional_period_bounds, parse_instant

# The target minutes as a bound JSON array indexed by category - 1,
# so SQL and the presented shape read one table of numbers.
_TARGETS_JSON = json.dumps(
    [REASSESSMENT_TARGET_MINUTES[c] for c in sorted(REASSESSMENT_TARGET_MINUTES)]
)
_DUE_SQL = (
    "strftime('%Y-%m-%dT%H:%M:%SZ', t.assessed_at,"
    " '+' || json_extract(:targets, '$[' || (t.category - 1) || ']')"
    " || ' minutes')"
)


def reassessment_overdue(
    store: Store,
    *,
    as_of: str | None = None,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[OverdueTriageAssessment]:
    """Undispositioned assessments past their reassessment target."""
    stamp = format_instant(parse_instant(as_of, field="as of")) if as_of else now_iso()
    branch_id = branch_filter_id(store, branch)
    rows = fetch_limited(
        store,
        # ASSESSMENT_SELECT and _DUE_SQL are closed literals.
        "SELECT c.*, " + _DUE_SQL.replace("t.", "c.") + " AS reassessment_due_at,"  # noqa: S608
        " CAST(ROUND((julianday(:as_of) - julianday("
        + _DUE_SQL.replace("t.", "c.")
        + ")) * 1440) AS INTEGER) AS minutes_overdue"
        " FROM (" + ASSESSMENT_SELECT + ") c WHERE c.disposition IS NULL"
        " AND reassessment_due_at < :as_of"
        " AND (:branch IS NULL OR c.branch_id = :branch)"
        " ORDER BY c.category, c.assessed_at, c.id",
        {"as_of": stamp, "branch": branch_id, "targets": _TARGETS_JSON},
        assessment_from_row,
        limit,
    )
    return cast(list[OverdueTriageAssessment], rows)


def category_summary(
    store: Store, *, from_date: str | None = None, to_date: str | None = None
) -> list[TriageCategorySummary]:
    """Assessments per category, zeroes included, over a period."""
    start, end = optional_period_bounds(from_date, to_date)
    counts = count_columns(
        "t",
        "disposition",
        (
            ("admit", "admitted"),
            ("treat_and_discharge", "treat_and_discharge"),
            ("refer", "referred"),
            ("euthanasia_discussed", "euthanasia_discussed"),
            ("dead_on_arrival", "dead_on_arrival"),
        ),
    )
    # dimension_rows/count_columns take closed literals only.
    return fetch_dimension_summary(
        store,
        "SELECT d.category AS category,",
        " COUNT(t.id) AS assessments,"
        " COALESCE(SUM(t.disposition IS NULL AND t.id IS NOT NULL), 0) AS pending,"
        + counts
        + " AVG(CASE WHEN t.disposition_at IS NOT NULL THEN"
        " (julianday(t.disposition_at) - julianday(t.assessed_at)) * 1440 END)"
        " AS avg_disposition_minutes",
        " FROM ("
        + dimension_rows(("1", "2", "3", "4", "5"), "category")
        + ") d LEFT JOIN triage_assessments t ON t.category = CAST(d.category AS INTEGER)"
        " AND (:start IS NULL OR (t.assessed_at >= :start AND t.assessed_at < :end))",
        " GROUP BY d.category ORDER BY d.ord",
        {"start": start, "end": end},
        category_summary_from_row,
    )
