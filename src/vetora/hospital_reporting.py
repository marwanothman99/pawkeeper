"""Ward census and overdue-discharge reporting.

The census counts cages and capacity per branch and cage kind
against the animals currently occupying them, critical ones called
out; the overdue list is open admissions whose estimated discharge
date has passed, most overdue first. Both aggregate in SQL.
"""

from __future__ import annotations

from vetora.branches import branch_filter_id
from vetora.common import fetch_results, with_days_overdue
from vetora.hospital import ADMISSION_SELECT
from vetora.results_hospital import (
    CensusRow,
    OverdueAdmission,
    admission_from_row,
    census_from_row,
)
from vetora.store import Store
from vetora.validation import parse_as_of, require_limit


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
    require_limit(limit)
    today = parse_as_of(as_of)
    branch_id = branch_filter_id(store, branch)
    rows = fetch_results(
        store,
        ADMISSION_SELECT + " WHERE a.status IN ('admitted', 'stable', 'critical')"
        " AND a.estimated_discharge_on IS NOT NULL AND a.estimated_discharge_on < ?"
        " AND (? IS NULL OR c.branch_id = ?)"
        " ORDER BY a.estimated_discharge_on, a.id LIMIT ?",
        (today.isoformat(), branch_id, branch_id, limit),
        convert=admission_from_row,
    )
    return with_days_overdue(
        rows, today, due_field="estimated_discharge_on", field="estimated discharge on"
    )
