"""Communication reports: summary counts and the stale queue.

Summary counts group in SQL by purpose and status, zeros included,
so a purpose nobody has used still reports rather than vanishing.
Stale means queued past the threshold with any quiet-hours deferral
already over: a message waiting out quiet hours is not stale, one
nobody sent after its window opened is.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from pawkeeper.common import fetch_dicts, fetch_results
from pawkeeper.communication_log import SELECT, STATUSES
from pawkeeper.communications import PURPOSES
from pawkeeper.registry import get_owner
from pawkeeper.results_reporting import (
    CommunicationSummary,
    StaleCommunications,
    communication_from_row,
)
from pawkeeper.store import Store
from pawkeeper.validation import format_instant, parse_instant, require_bounded_int, require_limit


def communication_summary(store: Store, *, owner_id: int | None = None) -> CommunicationSummary:
    """Counts by purpose and status, grouped in SQL, zeros included."""
    if owner_id is not None:
        get_owner(store, owner_id)
    rows = fetch_dicts(
        store,
        "SELECT purpose, status, COUNT(*) AS total FROM communications"
        " WHERE (? IS NULL OR owner_id = ?) GROUP BY purpose, status",
        (owner_id, owner_id),
    )
    by_purpose = {purpose: {status: 0 for status in STATUSES} for purpose in PURPOSES}
    by_status = {status: 0 for status in STATUSES}
    for row in rows:
        by_purpose[str(row["purpose"])][str(row["status"])] = int(row["total"])
        by_status[str(row["status"])] += int(row["total"])
    return {
        "owner_id": owner_id,
        "total": sum(by_status.values()),
        "by_status": by_status,
        "by_purpose": by_purpose,
    }


def stale_queued_communications(
    store: Store,
    *,
    older_than_hours: int = 48,
    as_of: str | None = None,
    limit: int = 200,
) -> StaleCommunications:
    """Queued past the threshold with any quiet-hours deferral over."""
    require_bounded_int(older_than_hours, field="older than hours", minimum=1, maximum=8760)
    require_limit(limit)
    moment = (
        parse_instant(as_of, field="as of") if as_of is not None else datetime.now(timezone.utc)
    )
    cutoff = format_instant(moment - timedelta(hours=older_than_hours))
    rows = fetch_results(
        store,
        SELECT + " WHERE m.status = 'queued' AND m.created_at <= ?"
        " AND (m.scheduled_after IS NULL OR m.scheduled_after <= ?)"
        " ORDER BY m.created_at, m.id LIMIT ?",
        (cutoff, format_instant(moment), limit),
        convert=communication_from_row,
    )
    return {
        "as_of": format_instant(moment),
        "older_than_hours": older_than_hours,
        "stale": len(rows),
        "communications": rows,
    }
