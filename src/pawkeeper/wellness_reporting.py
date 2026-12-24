"""Wellness compliance: how much of the programme is up to date.

Compliance counts active enrolments only - paused, completed and
cancelled programmes are not owed a check - grouped by the branch
of the staff member who enrolled the animal (animals themselves are
network-wide) and by species. An enrolment is up to date when its
next check falls after the as-of date; due that day is not yet
compliant, matching the overdue list, which claims it. The percent
is computed in SQL from the same counts the row reports, so the
figure can never disagree with its own numerator.
"""

from __future__ import annotations

from pawkeeper.branches import branch_filter_id
from pawkeeper.common import fetch_results
from pawkeeper.results_wellness import ComplianceRow, compliance_from_row
from pawkeeper.store import Store
from pawkeeper.validation import parse_as_of


def compliance_report(
    store: Store,
    *,
    as_of: str | None = None,
    branch: str | int | None = None,
    species: str | None = None,
) -> list[ComplianceRow]:
    """Up-to-date percent per branch and species, worst first."""
    today = parse_as_of(as_of)
    branch_id = branch_filter_id(store, branch)
    clean_species = species.strip().lower() if species else None
    return fetch_results(
        store,
        "SELECT b.code AS branch_code, a.species AS species,"
        " COUNT(*) AS enrolments,"
        " SUM(e.next_due_on > :today) AS up_to_date,"
        " SUM(e.next_due_on <= :today) AS overdue,"
        " ROUND(100.0 * SUM(e.next_due_on > :today) / COUNT(*), 1)"
        " AS compliance_percent"
        " FROM wellness_enrolments e"
        " JOIN animals a ON a.id = e.animal_id"
        " JOIN staff s ON s.id = e.enrolled_by"
        " JOIN branches b ON b.id = s.branch_id"
        " WHERE e.status = 'active'"
        " AND (:branch IS NULL OR s.branch_id = :branch)"
        " AND (:species IS NULL OR a.species = :species)"
        " GROUP BY b.code, a.species"
        " ORDER BY compliance_percent, b.code, a.species",
        {"today": today.isoformat(), "branch": branch_id, "species": clean_species},
        convert=compliance_from_row,
    )
