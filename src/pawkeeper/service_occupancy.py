"""Service-area occupancy: per-area load on one UTC date.

Peak concurrency sweeps the day's blocking bookings as half-open
events, so back-to-back bookings never inflate the peak the way a
raw count would; utilisation is that peak against capacity.
"""

from __future__ import annotations

import json
from datetime import timedelta

from pawkeeper.branches import branch_filter_id
from pawkeeper.results_services import ServiceOccupancy
from pawkeeper.service_bookings import BLOCKING_STATUSES
from pawkeeper.services import SERVICE_KINDS
from pawkeeper.store import Store
from pawkeeper.validation import format_instant, require_choice, utc_midnight


def service_occupancy(
    store: Store,
    *,
    on_date: str,
    kind: str | None = None,
    branch: str | int | None = None,
) -> list[ServiceOccupancy]:
    require_choice(kind, SERVICE_KINDS, field="kind")
    midnight = utc_midnight(on_date)
    day_start = format_instant(midnight)
    day_end = format_instant(midnight + timedelta(days=1))
    branch_id = branch_filter_id(store, branch)
    areas = store.connection.execute(
        "SELECT a.id AS area_id, a.name AS area_name, a.kind, a.capacity,"
        " br.code AS branch_code FROM service_areas a"
        " JOIN branches br ON br.id = a.branch_id"
        " WHERE (? IS NULL OR a.kind = ?) AND (? IS NULL OR a.branch_id = ?)"
        " ORDER BY br.code, a.kind, a.name, a.id",
        (kind, kind, branch_id, branch_id),
    ).fetchall()
    bookings = store.connection.execute(
        "SELECT area_id, starts_at, ends_at FROM service_bookings"
        " WHERE status IN (SELECT value FROM json_each(?))"
        " AND starts_at < ? AND ends_at > ? ORDER BY starts_at, id",
        (json.dumps(list(BLOCKING_STATUSES)), day_end, day_start),
    ).fetchall()
    by_area: dict[int, list[tuple[str, str]]] = {}
    for row in bookings:
        by_area.setdefault(int(row["area_id"]), []).append(
            (max(str(row["starts_at"]), day_start), min(str(row["ends_at"]), day_end))
        )
    report: list[ServiceOccupancy] = []
    for area_row in areas:
        windows = by_area.get(int(area_row["area_id"]), [])
        events = sorted(
            [(start, 1) for start, _end in windows] + [(end, -1) for _start, end in windows],
            key=lambda event: (event[0], event[1]),
        )
        peak = current = 0
        for _instant, delta in events:
            current += delta
            peak = max(peak, current)
        capacity = int(area_row["capacity"])
        report.append(
            {
                "area_id": int(area_row["area_id"]),
                "area_name": str(area_row["area_name"]),
                "kind": str(area_row["kind"]),
                "capacity": capacity,
                "branch_code": str(area_row["branch_code"]),
                "date": on_date,
                "bookings": len(windows),
                "peak_concurrent": peak,
                "utilisation_percent": round(100.0 * peak / capacity, 1),
            }
        )
    return report
