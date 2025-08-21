"""End-of-life reporting: overdue waits and branch/provider summaries.

The overdue lists judge the two waits a client feels: a body still
``arranged`` past the collection window (three days by default,
whatever the arrangement), and individual ashes cremated but still
unreturned past the return window (fourteen days). A wait that
started on day D is overdue once D + days has passed.

The branch summary counts deaths by arrangement type with open
arrangements, ashes awaiting return, condolences sent and deaths
still without one, optionally over a period judged by the death;
branches with no deaths in scope still list with zeroes. The
provider summary groups arrangements by provider name - the unnamed
group included, for burials and client collections with no provider
- by status and cremation type with fee totals, optionally over a
period judged by when the arrangement was made. Fees sum quoted
arrangement fees; the figure is work arranged, not revenue collected.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import cast

from vetora.body_care import BODY_CARE_SELECT
from vetora.common import fetch_limited, fetch_results
from vetora.results_end_of_life import (
    BranchEndOfLifeSummary,
    OverdueBodyCare,
    ProviderSummary,
    body_care_from_row,
    branch_summary_from_row,
    provider_summary_from_row,
)
from vetora.store import Store
from vetora.validation import (
    format_instant,
    optional_period_bounds,
    parse_as_of,
    parse_instant,
    require_bounded_int,
)

MAX_OVERDUE_DAYS = 365


def _overdue(
    store: Store,
    *,
    status: str,
    stamp_column: str,
    arrangement_type: str | None = None,
    as_of: str | None,
    days: int,
    limit: int,
) -> list[OverdueBodyCare]:
    require_bounded_int(days, field="days", minimum=0, maximum=MAX_OVERDUE_DAYS)
    today = parse_as_of(as_of, limit=limit)
    bound = format_instant(
        parse_instant(f"{today.isoformat()}T00:00:00Z", field="as of") - timedelta(days=days)
    )
    rows = fetch_limited(
        store,
        BODY_CARE_SELECT + f" WHERE c.status = ? AND c.{stamp_column} < ?"
        " AND (? IS NULL OR c.arrangement_type = ?)"
        f" ORDER BY c.{stamp_column}, c.id",
        (status, bound, arrangement_type, arrangement_type),
        body_care_from_row,
        limit,
    )
    overdue: list[OverdueBodyCare] = []
    for row in rows:
        started = str(row[stamp_column])[:10]  # type: ignore[literal-required]
        waited = (today - date.fromisoformat(started)).days
        overdue.append(cast(OverdueBodyCare, {**row, "days_overdue": waited - days}))
    return overdue


def collection_overdue(
    store: Store, *, as_of: str | None = None, days: int = 3, limit: int = 200
) -> list[OverdueBodyCare]:
    """Bodies still awaiting collection past the window, oldest first."""
    return _overdue(
        store, status="arranged", stamp_column="arranged_at", as_of=as_of, days=days, limit=limit
    )


def ashes_overdue(
    store: Store, *, as_of: str | None = None, days: int = 14, limit: int = 200
) -> list[OverdueBodyCare]:
    """Individual ashes cremated but unreturned past the window."""
    return _overdue(
        store,
        status="cremated",
        stamp_column="cremated_at",
        arrangement_type="individual_cremation",
        as_of=as_of,
        days=days,
        limit=limit,
    )


def branch_summary(
    store: Store, *, from_date: str | None = None, to_date: str | None = None
) -> list[BranchEndOfLifeSummary]:
    """Deaths and aftercare per branch, main branch first."""
    start, end = optional_period_bounds(from_date, to_date)
    return fetch_results(
        store,
        "SELECT b.id AS branch_id, b.code AS branch_code,"
        " b.name AS branch_name, COUNT(e.id) AS deaths,"
        " COALESCE(SUM(c.arrangement_type = 'individual_cremation'), 0)"
        " AS individual_cremations,"
        " COALESCE(SUM(c.arrangement_type = 'communal_cremation'), 0)"
        " AS communal_cremations,"
        " COALESCE(SUM(c.arrangement_type = 'burial'), 0) AS burials,"
        " COALESCE(SUM(c.arrangement_type = 'client_collection'), 0)"
        " AS client_collections,"
        " COALESCE(SUM(c.arrangement_type = 'donation'), 0) AS donations,"
        " COALESCE(SUM(c.status IN ('arranged', 'collected_by_provider',"
        " 'cremated')), 0) AS arrangements_open,"
        " COALESCE(SUM(c.arrangement_type = 'individual_cremation'"
        " AND c.status = 'cremated'), 0) AS ashes_awaiting_return,"
        " (SELECT COUNT(*) FROM condolence_communications x"
        " JOIN euthanasia_records d ON d.id = x.euthanasia_record_id"
        " WHERE d.branch_id = b.id"
        " AND (:start IS NULL OR (d.performed_at >= :start"
        " AND d.performed_at < :end))) AS condolences_sent,"
        " COALESCE(SUM(e.id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM"
        " condolence_communications x WHERE x.euthanasia_record_id = e.id)), 0)"
        " AS deaths_without_condolence,"
        " COALESCE(SUM(c.fee_cents), 0) AS body_care_fees_cents"
        " FROM branches b"
        " LEFT JOIN euthanasia_records e ON e.branch_id = b.id"
        " AND (:start IS NULL OR (e.performed_at >= :start"
        " AND e.performed_at < :end))"
        " LEFT JOIN body_care_arrangements c ON c.euthanasia_record_id = e.id"
        " GROUP BY b.id ORDER BY b.is_main DESC, b.code, b.id",
        {"start": start, "end": end},
        convert=branch_summary_from_row,
    )


def provider_summary(
    store: Store, *, from_date: str | None = None, to_date: str | None = None
) -> list[ProviderSummary]:
    """Arrangements per provider, unnamed last, busiest first."""
    start, end = optional_period_bounds(from_date, to_date)
    return fetch_results(
        store,
        "SELECT c.provider_name, COUNT(*) AS arrangements,"
        " COALESCE(SUM(c.status = 'arranged'), 0) AS arranged,"
        " COALESCE(SUM(c.status = 'collected_by_provider'), 0)"
        " AS collected_by_provider,"
        " COALESCE(SUM(c.status = 'cremated'), 0) AS cremated,"
        " COALESCE(SUM(c.status = 'ashes_returned'), 0) AS ashes_returned,"
        " COALESCE(SUM(c.status = 'completed'), 0) AS completed,"
        " COALESCE(SUM(c.arrangement_type = 'individual_cremation'), 0)"
        " AS individual_cremations,"
        " COALESCE(SUM(c.arrangement_type = 'communal_cremation'), 0)"
        " AS communal_cremations,"
        " COALESCE(SUM(c.fee_cents), 0) AS fees_cents"
        " FROM body_care_arrangements c"
        " WHERE (:start IS NULL OR (c.arranged_at >= :start"
        " AND c.arranged_at < :end))"
        " GROUP BY c.provider_name"
        " ORDER BY c.provider_name IS NULL, arrangements DESC, c.provider_name",
        {"start": start, "end": end},
        convert=provider_summary_from_row,
    )
