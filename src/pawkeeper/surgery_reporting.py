"""Surgery reporting: theatre utilisation and case outcomes in SQL.

The period bounds cases by their scheduled start. Theatre utilisation
is booked minutes over the whole period's minutes, in basis points,
so the denominator is stated rather than hidden behind an assumed
operating day. Outcomes count discharged results alongside cancelled
and postponed cases, because all three are how a scheduled case ends.
"""

from __future__ import annotations

import json

from pawkeeper.branches import branch_filter_id
from pawkeeper.common import fetch_results
from pawkeeper.resource_conflicts import SURGERY_BLOCKING_STATUSES
from pawkeeper.results_reporting import (
    ProcedureOutcome,
    SurgeryDayCounts,
    SurgeryReport,
    TheatreUtilisation,
    procedure_outcome_from_row,
    theatre_utilisation_from_row,
)
from pawkeeper.store import Store
from pawkeeper.validation import period_bounds


def surgery_report(
    store: Store,
    *,
    from_date: str,
    to_date: str,
    branch: str | int | None = None,
) -> SurgeryReport:
    start, end, days = period_bounds(from_date, to_date)
    branch_id = branch_filter_id(store, branch)
    theatres = fetch_results(
        store,
        "SELECT r.id AS theatre_room_id, r.name AS theatre_name,"
        " br.code AS branch_code, COUNT(c.id) AS cases,"
        " COALESCE(SUM(CAST(ROUND((julianday(c.ends_at) - julianday(c.starts_at)) * 1440)"
        "                   AS INTEGER)), 0) AS booked_minutes"
        " FROM rooms r JOIN branches br ON br.id = r.branch_id"
        " LEFT JOIN surgery_cases c ON c.theatre_room_id = r.id"
        "   AND c.starts_at >= ? AND c.starts_at < ?"
        "   AND c.status IN (SELECT value FROM json_each(?))"
        " WHERE r.kind = 'surgery' AND (? IS NULL OR r.branch_id = ?)"
        " GROUP BY r.id, r.name, br.code ORDER BY br.code, r.name, r.id",
        (start, end, json.dumps(list(SURGERY_BLOCKING_STATUSES)), branch_id, branch_id),
        convert=theatre_utilisation_from_row,
    )
    by_procedure: list[ProcedureOutcome] = fetch_results(
        store,
        "SELECT p.code AS procedure_code, p.name AS procedure_name,"
        " COUNT(*) AS cases,"
        " SUM(CASE WHEN c.status = 'discharged' THEN 1 ELSE 0 END) AS discharged,"
        " SUM(CASE WHEN c.status = 'cancelled' THEN 1 ELSE 0 END) AS cancelled,"
        " SUM(CASE WHEN c.status = 'postponed' THEN 1 ELSE 0 END) AS postponed"
        " FROM surgery_cases c JOIN surgery_procedures p ON p.id = c.procedure_id"
        " JOIN rooms r ON r.id = c.theatre_room_id"
        " WHERE c.starts_at >= ? AND c.starts_at < ?"
        " AND (? IS NULL OR r.branch_id = ?)"
        " GROUP BY p.id, p.code, p.name ORDER BY cases DESC, p.code",
        (start, end, branch_id, branch_id),
        convert=procedure_outcome_from_row,
    )
    by_status = store.connection.execute(
        "SELECT c.status, COUNT(*) AS total FROM surgery_cases c"
        " JOIN rooms r ON r.id = c.theatre_room_id"
        " WHERE c.starts_at >= ? AND c.starts_at < ?"
        " AND (? IS NULL OR r.branch_id = ?) GROUP BY c.status ORDER BY c.status",
        (start, end, branch_id, branch_id),
    ).fetchall()
    by_outcome = store.connection.execute(
        "SELECT CASE WHEN c.status IN ('cancelled', 'postponed') THEN c.status"
        "            ELSE c.outcome END AS outcome, COUNT(*) AS total"
        " FROM surgery_cases c JOIN rooms r ON r.id = c.theatre_room_id"
        " WHERE c.starts_at >= ? AND c.starts_at < ?"
        " AND (? IS NULL OR r.branch_id = ?)"
        " AND (c.outcome IS NOT NULL OR c.status IN ('cancelled', 'postponed'))"
        " GROUP BY outcome ORDER BY outcome",
        (start, end, branch_id, branch_id),
    ).fetchall()
    activity = store.connection.execute(
        "SELECT"
        " (SELECT COUNT(*) FROM surgery_complications x"
        "   JOIN surgery_cases c ON c.id = x.case_id"
        "   JOIN rooms r ON r.id = c.theatre_room_id"
        "   WHERE x.recorded_at >= ? AND x.recorded_at < ?"
        "   AND (? IS NULL OR r.branch_id = ?)) AS complications,"
        " (SELECT COUNT(*) FROM anaesthesia_drugs d"
        "   JOIN surgery_cases c ON c.id = d.case_id"
        "   JOIN rooms r ON r.id = c.theatre_room_id"
        "   WHERE d.status = 'administered' AND d.administered_at >= ?"
        "   AND d.administered_at < ? AND (? IS NULL OR r.branch_id = ?))"
        "   AS drugs_administered,"
        " (SELECT COUNT(*) FROM surgery_vitals v"
        "   JOIN surgery_cases c ON c.id = v.case_id"
        "   JOIN rooms r ON r.id = c.theatre_room_id"
        "   WHERE v.recorded_at >= ? AND v.recorded_at < ?"
        "   AND (? IS NULL OR r.branch_id = ?)) AS vitals_observations",
        (start, end, branch_id, branch_id) * 3,
    ).fetchone()
    period_minutes = days * 24 * 60
    theatre_rows: list[TheatreUtilisation] = [
        {**row, "utilisation_bps": row["booked_minutes"] * 10000 // period_minutes}
        for row in theatres
    ]
    return {
        "from": from_date,
        "to": to_date,
        "days": days,
        "by_theatre": theatre_rows,
        "by_procedure": by_procedure,
        "by_status": {row["status"]: int(row["total"]) for row in by_status},
        "by_outcome": {row["outcome"]: int(row["total"]) for row in by_outcome},
        "complications": int(activity["complications"]),
        "drugs_administered": int(activity["drugs_administered"]),
        "vitals_observations": int(activity["vitals_observations"]),
    }


def surgery_day_counts(store: Store, *, day_start: str, day_end: str) -> SurgeryDayCounts:
    """Today's scheduled cases by status plus cases currently in care."""
    rows = store.connection.execute(
        "SELECT status, COUNT(*) AS total FROM surgery_cases"
        " WHERE starts_at >= ? AND starts_at < ? GROUP BY status ORDER BY status",
        (day_start, day_end),
    ).fetchall()
    active = store.connection.execute(
        "SELECT COUNT(*) FROM surgery_cases"
        " WHERE status IN ('admitted', 'anaesthetised', 'in_progress', 'recovery')"
    ).fetchone()[0]
    return {
        "surgery_cases_by_status": {row["status"]: int(row["total"]) for row in rows},
        "surgery_cases_in_care": int(active),
    }
