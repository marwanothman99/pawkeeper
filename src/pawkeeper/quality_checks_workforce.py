"""Data-quality checks over staff registration and CPD.

Registration standing cannot honestly block clinical mutations -
the actor name is attribution, not identity - so these checks are
the enforcement surface: suspended or lapsed staff, lapsed staff
with recent clinical activity, and last year's CPD shortfall
(the current year is still being earned, so judging it would flag
everyone in January).
"""

from __future__ import annotations

from pawkeeper.quality_types import CheckRow, CheckSpec, check_table

_ROWS: tuple[CheckRow, ...] = (
    (
        "staff_registration_suspended",
        "error",
        "staff_registration",
        "Active staff whose professional registration is suspended",
        "SELECT r.id AS entity_id,"
        " s.full_name || ' is suspended by ' || r.body"
        " || ' (' || r.registration_number || '): '"
        " || COALESCE(r.status_reason, 'no reason recorded') AS detail,"
        " s.branch_id AS branch_id FROM staff_registrations r"
        " JOIN staff s ON s.id = r.staff_id"
        " WHERE r.status = 'suspended' AND s.active = 1",
        "s.branch_id",
        "r.id",
        False,
    ),
    (
        "staff_registration_lapsed",
        "warning",
        "staff_registration",
        "Active staff whose registration has lapsed or passed renewal",
        "SELECT r.id AS entity_id,"
        " s.full_name || ' registration with ' || r.body"
        " || ' renews_on ' || r.renews_on || ' is ' || r.status AS detail,"
        " s.branch_id AS branch_id FROM staff_registrations r"
        " JOIN staff s ON s.id = r.staff_id"
        " WHERE s.active = 1 AND (r.status = 'lapsed'"
        " OR (r.status = 'active' AND r.renews_on < :today))",
        "s.branch_id",
        "r.id",
        False,
    ),
    (
        "staff_lapsed_clinical_activity",
        "error",
        "staff",
        "Lapsed/suspended staff with clinical activity in the last 90 days",
        "SELECT s.id AS entity_id,"
        " s.full_name || ' has no active registration but recorded"
        " clinical activity in the last 90 days' AS detail,"
        " s.branch_id AS branch_id FROM staff s"
        " WHERE s.active = 1"
        " AND EXISTS (SELECT 1 FROM staff_registrations r"
        "             WHERE r.staff_id = s.id"
        "             AND (r.status IN ('lapsed', 'suspended')"
        "                  OR (r.status = 'active' AND r.renews_on < :today)))"
        " AND NOT EXISTS (SELECT 1 FROM staff_registrations r"
        "                 WHERE r.staff_id = s.id AND r.status = 'active'"
        "                 AND r.renews_on >= :today)"
        " AND (EXISTS (SELECT 1 FROM visits v"
        "              WHERE v.veterinarian_id = s.id"
        "              AND v.started_at >= date(:today, '-90 days')"
        "              AND v.started_at <= :now)"
        "      OR EXISTS (SELECT 1 FROM prescriptions p"
        "                 WHERE p.prescriber_id = s.id"
        "                 AND p.issued_at >= date(:today, '-90 days')"
        "                 AND p.issued_at <= :now)"
        "      OR EXISTS (SELECT 1 FROM surgery_cases c"
        "                 WHERE c.surgeon_id = s.id"
        "                 AND c.starts_at >= date(:today, '-90 days')"
        "                 AND c.starts_at <= :now))",
        "s.branch_id",
        "s.id",
        False,
    ),
    (
        "cpd_shortfall_previous_year",
        "warning",
        "staff",
        "Active staff below their role CPD target last year",
        "SELECT s.id AS entity_id,"
        " s.full_name || ' recorded '"
        " || printf('%.1f', COALESCE(SUM(c.hours_tenths), 0) / 10.0)"
        " || ' of ' || printf('%.1f', q.target_hours_tenths / 10.0)"
        " || ' CPD hours in ' || q.year AS detail,"
        " s.branch_id AS branch_id FROM staff s"
        " JOIN cpd_requirements q ON q.role = s.role"
        " AND q.year = CAST(strftime('%Y', :today) AS INTEGER) - 1"
        " LEFT JOIN cpd_records c ON c.staff_id = s.id"
        " AND CAST(strftime('%Y', c.completed_on) AS INTEGER) = q.year"
        " WHERE s.active = 1"
        " AND (:branch_id IS NULL OR s.branch_id = :branch_id)"
        " GROUP BY s.id"
        " HAVING COALESCE(SUM(c.hours_tenths), 0) < q.target_hours_tenths"
        " ORDER BY s.id",
        "",
        None,
        False,
    ),
)

CHECKS: tuple[CheckSpec, ...] = check_table(_ROWS)
