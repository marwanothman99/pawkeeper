"""Point-in-time operational views: one day's appointments, kennel occupancy.

Split from ``reporting`` at the period/point seam: period reports
aggregate a validated date range, these answer "what does this one
day look like" for the appointment summary and kennel occupancy
commands. Both are set-based SQL; nothing loads whole tables.
"""

from __future__ import annotations

from datetime import timedelta

from pawkeeper.branches import branch_filter_id
from pawkeeper.common import fetch_results
from pawkeeper.results_reporting import (
    DailySummary,
    KennelOccupancy,
    daily_vet_from_row,
    kennel_occupancy_from_row,
)
from pawkeeper.store import Store
from pawkeeper.validation import format_instant, utc_midnight


def daily_summary(store: Store, *, on_date: str) -> DailySummary:
    """Counts by status and booked minutes per veterinarian for one UTC day."""
    start = utc_midnight(on_date)
    day_start, day_end = format_instant(start), format_instant(start + timedelta(days=1))
    status_rows = store.connection.execute(
        "SELECT status, COUNT(*) AS total FROM appointments"
        " WHERE starts_at >= ? AND starts_at < ? GROUP BY status ORDER BY status",
        (day_start, day_end),
    ).fetchall()
    vet_rows = fetch_results(
        store,
        "SELECT s.id AS veterinarian_id, s.full_name AS veterinarian_name,"
        " COUNT(*) AS appointments,"
        " SUM(CAST(ROUND((julianday(ap.ends_at) - julianday(ap.starts_at)) * 1440) AS INTEGER))"
        "   AS booked_minutes"
        " FROM appointments ap JOIN staff s ON s.id = ap.veterinarian_id"
        " WHERE ap.starts_at >= ? AND ap.starts_at < ?"
        " AND ap.status IN ('booked', 'checked_in', 'completed')"
        " GROUP BY s.id, s.full_name ORDER BY s.full_name, s.id",
        (day_start, day_end),
        convert=daily_vet_from_row,
    )
    return {
        "date": on_date,
        "by_status": {row["status"]: int(row["total"]) for row in status_rows},
        "by_veterinarian": vet_rows,
    }


def occupancy(
    store: Store, *, on_date: str, branch: str | int | None = None
) -> list[KennelOccupancy]:
    """Animals present per kennel on one UTC date, grouped in SQL."""
    start = utc_midnight(on_date)
    day_start = format_instant(start)
    day_end = format_instant(start + timedelta(days=1))
    branch_id = branch_filter_id(store, branch)
    return fetch_results(
        store,
        "SELECT k.id AS kennel_id, k.name AS kennel_name, k.capacity,"
        " br.code AS branch_code, COUNT(b.id) AS animals_present"
        " FROM kennels k JOIN branches br ON br.id = k.branch_id"
        " LEFT JOIN boarding_stays b"
        "   ON b.kennel_id = k.id AND b.status IN ('reserved', 'checked_in')"
        "   AND b.starts_at < ? AND b.ends_at > ?"
        " WHERE (? IS NULL OR k.branch_id = ?)"
        " GROUP BY k.id, k.name, k.capacity, br.code ORDER BY br.code, k.name, k.id",
        (day_end, day_start, branch_id, branch_id),
        convert=kennel_occupancy_from_row,
    )
