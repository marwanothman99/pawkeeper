"""Dental reporting: overdue pending work and the per-animal summary.

Overdue means planned or scheduled with a planned date before the
as-of date; work planned for that date itself is due, not overdue.
The summary's finding counts describe the latest chart only - the
current state of the mouth - while its treatment tallies cover the
animal's whole dental history.
"""

from __future__ import annotations

from vetora.common import fetch_results
from vetora.dental import latest_dental_chart
from vetora.dental_treatments import TREATMENT_SELECT
from vetora.registry import get_animal
from vetora.results_dental import (
    DentalSummary,
    OverdueDentalTreatment,
    dental_treatment_from_row,
)
from vetora.store import Store
from vetora.validation import parse_as_of, parse_date, require_limit


def overdue_dental_treatments(
    store: Store, *, as_of: str | None = None, limit: int = 200
) -> list[OverdueDentalTreatment]:
    """Pending treatments whose planned date has passed, oldest first."""
    require_limit(limit)
    today = parse_as_of(as_of)
    rows = fetch_results(
        store,
        TREATMENT_SELECT + " WHERE t.status IN ('planned', 'scheduled')"
        " AND t.planned_on < ? ORDER BY t.planned_on, t.id LIMIT ?",
        (today.isoformat(), limit),
        convert=dental_treatment_from_row,
    )
    return [
        {
            **row,
            "days_overdue": (today - parse_date(row["planned_on"], field="planned on")).days,
        }
        for row in rows
    ]


def dental_summary(store: Store, *, animal_id: int, as_of: str | None = None) -> DentalSummary:
    """One animal's dental position: latest chart, its findings, work pending."""
    animal = get_animal(store, animal_id)
    today = parse_as_of(as_of)
    latest = latest_dental_chart(store, animal_id)
    counts: dict[str, int] = {}
    if latest is not None:
        counts = {
            str(row[0]): int(row[1])
            for row in store.connection.execute(
                "SELECT finding, COUNT(*) FROM tooth_findings"
                " WHERE chart_id = ? GROUP BY finding ORDER BY finding",
                (latest["id"],),
            )
        }
    tallies = store.connection.execute(
        "SELECT (SELECT COUNT(*) FROM dental_charts WHERE animal_id = :animal),"
        " COALESCE(SUM(status IN ('planned', 'scheduled')), 0),"
        " COALESCE(SUM(status IN ('planned', 'scheduled')"
        "   AND planned_on < :today), 0),"
        " COALESCE(SUM(status = 'done'), 0)"
        " FROM dental_treatments WHERE animal_id = :animal",
        {"animal": animal_id, "today": today.isoformat()},
    ).fetchone()
    return {
        "animal_id": animal_id,
        "animal_name": animal["name"],
        "charts": int(tallies[0]),
        "latest_chart": latest,
        "teeth_charted": sum(counts.values()),
        "finding_counts": counts,
        "pending_treatments": int(tallies[1]),
        "overdue_treatments": int(tallies[2]),
        "done_treatments": int(tallies[3]),
    }
