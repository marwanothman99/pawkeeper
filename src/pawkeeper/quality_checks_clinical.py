"""Data-quality checks over scheduling and visit records.

Stale-state checks name work the diary still believes is happening:
booked appointments in the past, animals checked in and never
completed, treatments planned and forgotten. Link checks name rows
whose foreign keys resolve but disagree with each other (a visit
attached to another animal's appointment), which no FK can express.
"""

from __future__ import annotations

from pawkeeper.quality_types import CheckSpec, branch_check

CHECKS: tuple[CheckSpec, ...] = (
    branch_check(
        "appointment_booked_past",
        "warning",
        "appointment",
        "Appointments still booked after their end time",
        "SELECT ap.id AS entity_id,"
        " 'booked appointment ended ' || ap.ends_at || ' without an outcome' AS detail,"
        " r.branch_id AS branch_id FROM appointments ap"
        " JOIN rooms r ON r.id = ap.room_id"
        " WHERE ap.status = 'booked' AND ap.ends_at < :now",
        branch_column="r.branch_id",
        order="ap.id",
    ),
    branch_check(
        "appointment_checked_in_stale",
        "warning",
        "appointment",
        "Animals checked in and never completed",
        "SELECT ap.id AS entity_id,"
        " 'checked in for appointment ending ' || ap.ends_at"
        " || ' and never completed' AS detail,"
        " r.branch_id AS branch_id FROM appointments ap"
        " JOIN rooms r ON r.id = ap.room_id"
        " WHERE ap.status = 'checked_in' AND ap.ends_at < :now",
        branch_column="r.branch_id",
        order="ap.id",
    ),
    CheckSpec(
        code="appointment_overlap",
        severity="error",
        entity="appointment",
        description="Overlapping appointments sharing a veterinarian, room or animal",
        branch_scoped=True,
        sql=(
            "SELECT a.id AS entity_id,"
            " 'overlaps appointment ' || b.id || ' on ' || CASE"
            " WHEN a.veterinarian_id = b.veterinarian_id THEN 'veterinarian'"
            " WHEN a.room_id = b.room_id THEN 'room' ELSE 'animal' END AS detail,"
            " r.branch_id AS branch_id FROM appointments a"
            " JOIN appointments b ON b.id > a.id"
            " AND a.starts_at < b.ends_at AND b.starts_at < a.ends_at"
            " AND (a.veterinarian_id = b.veterinarian_id OR a.room_id = b.room_id"
            "      OR a.animal_id = b.animal_id)"
            " JOIN rooms r ON r.id = a.room_id"
            " WHERE a.status IN ('booked', 'checked_in', 'completed')"
            " AND b.status IN ('booked', 'checked_in', 'completed')"
            " AND (:branch_id IS NULL OR r.branch_id = :branch_id)"
            " ORDER BY a.id, b.id"
        ),
    ),
    branch_check(
        "visit_open_stale",
        "warning",
        "visit",
        "Visits left open for more than two days",
        "SELECT v.id AS entity_id,"
        " 'visit open since ' || v.started_at AS detail,"
        " s.branch_id AS branch_id FROM visits v"
        " JOIN staff s ON s.id = v.veterinarian_id"
        " WHERE v.status = 'open' AND v.started_at < :visit_open_before",
        branch_column="s.branch_id",
        order="v.id",
    ),
    branch_check(
        "visit_appointment_mismatch",
        "error",
        "visit",
        "Visits linked to an appointment for another animal or vet",
        "SELECT v.id AS entity_id,"
        " 'visit animal/vet disagree with appointment ' || ap.id AS detail,"
        " s.branch_id AS branch_id FROM visits v"
        " JOIN appointments ap ON ap.id = v.appointment_id"
        " JOIN staff s ON s.id = v.veterinarian_id"
        " WHERE (ap.animal_id != v.animal_id"
        " OR ap.veterinarian_id != v.veterinarian_id)",
        branch_column="s.branch_id",
        order="v.id",
    ),
    branch_check(
        "treatment_planned_old",
        "warning",
        "treatment",
        "Treatments still planned 30 days after the visit",
        "SELECT t.id AS entity_id,"
        " 'planned ' || t.kind || ' from visit starting ' || v.started_at"
        " || ' never done or cancelled' AS detail,"
        " s.branch_id AS branch_id FROM treatments t"
        " JOIN visits v ON v.id = t.visit_id"
        " JOIN staff s ON s.id = v.veterinarian_id"
        " WHERE t.status = 'planned' AND v.started_at < :treatment_before",
        branch_column="s.branch_id",
        order="t.id",
    ),
    branch_check(
        "treatment_dangling_price_code",
        "warning",
        "treatment",
        "Treatments priced with a code missing from the price list",
        "SELECT t.id AS entity_id,"
        " 'price code ' || t.price_code || ' is not on the price list' AS detail,"
        " s.branch_id AS branch_id FROM treatments t"
        " JOIN visits v ON v.id = t.visit_id"
        " JOIN staff s ON s.id = v.veterinarian_id"
        " WHERE t.price_code IS NOT NULL AND NOT EXISTS"
        " (SELECT 1 FROM price_items p WHERE p.code = t.price_code)",
        branch_column="s.branch_id",
        order="t.id",
    ),
    branch_check(
        "waitlist_link_mismatch",
        "error",
        "waitlist_entry",
        "Waitlist status and booked appointment link disagree",
        "SELECT w.id AS entity_id,"
        " 'entry is ' || w.status || ' but appointment link is '"
        " || COALESCE(CAST(w.appointment_id AS TEXT), 'missing') AS detail,"
        " r.branch_id AS branch_id FROM waitlist_entries w"
        " LEFT JOIN rooms r ON r.id = w.room_id"
        " LEFT JOIN appointments ap ON ap.id = w.appointment_id"
        " WHERE ((w.status = 'booked' AND w.appointment_id IS NULL)"
        " OR (w.status != 'booked' AND w.appointment_id IS NOT NULL)"
        " OR (ap.id IS NOT NULL AND ap.animal_id != w.animal_id))",
        branch_column="r.branch_id",
        order="w.id",
    ),
)
