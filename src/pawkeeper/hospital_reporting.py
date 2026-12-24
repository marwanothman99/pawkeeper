"""Ward census and overdue-discharge reporting.

The census counts cages and capacity per branch and cage kind
against the animals currently occupying them, critical ones called
out; the overdue list is open admissions whose estimated discharge
date has passed, most overdue first. Both aggregate in SQL.
"""

from __future__ import annotations

from pawkeeper.branches import branch_filter_id
from pawkeeper.common import fetch_results
from pawkeeper.common_summaries import fetch_overdue
from pawkeeper.hospital import ADMISSION_SELECT
from pawkeeper.results_hospital import (
    CensusRow,
    OverdueAdmission,
    admission_from_row,
    census_from_row,
)
from pawkeeper.store import Store


def ward_census(store: Store, *, branch: str | int | None = None) -> list[CensusRow]:
    """Cages, capacity and occupancy per branch and cage kind."""
    branch_id = branch_filter_id(store, branch)
    return fetch_results(
        store,
        "WITH totals AS ("
        " SELECT c.branch_id, c.kind, COUNT(*) AS cages,"
        "  SUM(c.capacity) AS capacity FROM ward_cages c"
        "  WHERE (? IS NULL OR c.branch_id = ?) GROUP BY c.branch_id, c.kind),"
        " occupancy AS ("
        "  SELECT c.branch_id, c.kind, COUNT(*) AS occupied,"
        "   SUM(a.status = 'critical') AS critical"
        "  FROM admissions a JOIN ward_cages c ON c.id = a.cage_id"
        "  WHERE a.status IN ('admitted', 'stable', 'critical')"
        "  GROUP BY c.branch_id, c.kind)"
        " SELECT b.code AS branch_code, t.kind, t.cages, t.capacity,"
        "  COALESCE(o.occupied, 0) AS occupied,"
        "  t.capacity - COALESCE(o.occupied, 0) AS available,"
        "  COALESCE(o.critical, 0) AS critical"
        " FROM totals t JOIN branches b ON b.id = t.branch_id"
        " LEFT JOIN occupancy o ON o.branch_id = t.branch_id AND o.kind = t.kind"
        " ORDER BY b.code, t.kind",
        (branch_id, branch_id),
        convert=census_from_row,
    )


def overdue_admissions(
    store: Store, *, as_of: str | None = None, branch: str | int | None = None, limit: int = 200
) -> list[OverdueAdmission]:
    """Open admissions past their estimated discharge date, worst first."""
    return fetch_overdue(
        store,
        ADMISSION_SELECT + " WHERE a.status IN ('admitted', 'stable', 'critical')"
        " AND a.estimated_discharge_on IS NOT NULL"
        " AND a.estimated_discharge_on < :today"
        " AND (:branch IS NULL OR c.branch_id = :branch)"
        " ORDER BY a.estimated_discharge_on, a.id",
        {"branch": branch_filter_id(store, branch)},
        admission_from_row,
        as_of=as_of,
        limit=limit,
        due_field="estimated_discharge_on",
        field="estimated discharge on",
    )
