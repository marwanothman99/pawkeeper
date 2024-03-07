"""Data-quality checks over scheduling and visit records.

Stale-state checks name work the diary still believes is happening:
booked appointments in the past, animals checked in and never
completed, treatments planned and forgotten. Link checks name rows
whose foreign keys resolve but disagree with each other (a visit
attached to another animal's appointment), which no FK can express.
"""

from __future__ import annotations

from vetora.quality_types import CheckSpec

CHECKS: tuple[CheckSpec, ...] = (
    CheckSpec(
        code="appointment_booked_past",
        severity="warning",
        entity="appointment",
        description="Appointments still booked after their end time",
        branch_scoped=True,
        sql=(
            "SELECT ap.id AS entity_id,"
            " 'booked appointment ended ' || ap.ends_at || ' without an outcome' AS detail,"
            " r.branch_id AS branch_id FROM appointments ap"
            " JOIN rooms r ON r.id = ap.room_id"
            " WHERE ap.status = 'booked' AND ap.ends_at < :now"
            " AND (:branch_id IS NULL OR r.branch_id = :branch_id) ORDER BY ap.id"
        ),
    ),
    CheckSpec(
        code="appointment_checked_in_stale",
        severity="warning",
        entity="appointment",
        description="Animals checked in and never completed",
        branch_scoped=True,
        sql=(
            "SELECT ap.id AS entity_id,"
            " 'checked in for appointment ending ' || ap.ends_at"
            " || ' and never completed' AS detail,"
            " r.branch_id AS branch_id FROM appointments ap"
            " JOIN rooms r ON r.id = ap.room_id"
            " WHERE ap.status = 'checked_in' AND ap.ends_at < :now"
            " AND (:branch_id IS NULL OR r.branch_id = :branch_id) ORDER BY ap.id"
        ),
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
    CheckSpec(
        code="visit_open_stale",
        severity="warning",
        entity="visit",
        description="Visits left open for more than two days",
        branch_scoped=True,
        sql=(
            "SELECT v.id AS entity_id,"
            " 'visit open since ' || v.started_at AS detail,"
            " s.branch_id AS branch_id FROM visits v"
            " JOIN staff s ON s.id = v.veterinarian_id"
            " WHERE v.status = 'open' AND v.started_at < :visit_open_before"
            " AND (:branch_id IS NULL OR s.branch_id = :branch_id) ORDER BY v.id"
        ),
    ),
    CheckSpec(
        code="visit_appointment_mismatch",
        severity="error",
        entity="visit",
        description="Visits linked to an appointment for another animal or vet",
        branch_scoped=True,
        sql=(
            "SELECT v.id AS entity_id,"
            " 'visit animal/vet disagree with appointment ' || ap.id AS detail,"
            " s.branch_id AS branch_id FROM visits v"
            " JOIN appointments ap ON ap.id = v.appointment_id"
            " JOIN staff s ON s.id = v.veterinarian_id"
            " WHERE (ap.animal_id != v.animal_id"
            " OR ap.veterinarian_id != v.veterinarian_id)"
            " AND (:branch_id IS NULL OR s.branch_id = :branch_id) ORDER BY v.id"
        ),
    ),
    CheckSpec(
        code="treatment_planned_old",
        severity="warning",
        entity="treatment",
        description="Treatments still planned 30 days after the visit",
        branch_scoped=True,
        sql=(
            "SELECT t.id AS entity_id,"
            " 'planned ' || t.kind || ' from visit starting ' || v.started_at"
            " || ' never done or cancelled' AS detail,"
            " s.branch_id AS branch_id FROM treatments t"
            " JOIN visits v ON v.id = t.visit_id"
            " JOIN staff s ON s.id = v.veterinarian_id"
            " WHERE t.status = 'planned' AND v.started_at < :treatment_before"
            " AND (:branch_id IS NULL OR s.branch_id = :branch_id) ORDER BY t.id"
        ),
    ),
    CheckSpec(
        code="treatment_dangling_price_code",
        severity="warning",
        entity="treatment",
        description="Treatments priced with a code missing from the price list",
        branch_scoped=True,
        sql=(
            "SELECT t.id AS entity_id,"
            " 'price code ' || t.price_code || ' is not on the price list' AS detail,"
            " s.branch_id AS branch_id FROM treatments t"
            " JOIN visits v ON v.id = t.visit_id"
            " JOIN staff s ON s.id = v.veterinarian_id"
            " WHERE t.price_code IS NOT NULL AND NOT EXISTS"
            " (SELECT 1 FROM price_items p WHERE p.code = t.price_code)"
            " AND (:branch_id IS NULL OR s.branch_id = :branch_id) ORDER BY t.id"
        ),
    ),
    CheckSpec(
        code="waitlist_link_mismatch",
        severity="error",
        entity="waitlist_entry",
        description="Waitlist status and booked appointment link disagree",
        branch_scoped=True,
        sql=(
            "SELECT w.id AS entity_id,"
            " 'entry is ' || w.status || ' but appointment link is '"
            " || COALESCE(CAST(w.appointment_id AS TEXT), 'missing') AS detail,"
            " r.branch_id AS branch_id FROM waitlist_entries w"
            " LEFT JOIN rooms r ON r.id = w.room_id"
            " LEFT JOIN appointments ap ON ap.id = w.appointment_id"
            " WHERE ((w.status = 'booked' AND w.appointment_id IS NULL)"
            " OR (w.status != 'booked' AND w.appointment_id IS NOT NULL)"
            " OR (ap.id IS NOT NULL AND ap.animal_id != w.animal_id))"
            " AND (:branch_id IS NULL OR r.branch_id = :branch_id) ORDER BY w.id"
        ),
    ),
)
