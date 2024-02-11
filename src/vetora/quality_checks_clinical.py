"""Data-quality checks over scheduling and clinical records.

Stale-state checks name work the diary still believes is happening:
booked appointments in the past, animals checked in and never
completed, treatments planned and forgotten. Link checks name rows
whose foreign keys resolve but disagree with each other (a visit
attached to another animal's appointment), which no FK can express.
"""

from __future__ import annotations

from datetime import timedelta

from vetora.quality_types import CheckSpec, ProbeFinding, QualityContext
from vetora.store import Store
from vetora.vaccinations import vaccinations_due


def _vaccination_overdue(store: Store, context: QualityContext) -> list[ProbeFinding]:
    """Reuse the latest-dose rule instead of re-deriving it in SQL.

    The vaccination report already owns "only the most recent dose of
    each vaccine counts"; quality surfaces the same overdue list as
    findings so the two can never disagree.
    """
    yesterday = (context.as_of.date() - timedelta(days=1)).isoformat()
    return [
        (
            "vaccination",
            int(row["id"]),
            f"{row['vaccine']} booster for {row['animal_name']} was due {row['due_on']}",
            None,
        )
        for row in vaccinations_due(store, on_or_before=yesterday, limit=None)
    ]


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
        code="lab_order_visit_mismatch",
        severity="error",
        entity="lab_order",
        description="Lab orders linked to a visit for a different animal",
        branch_scoped=True,
        sql=(
            "SELECT o.id AS entity_id,"
            " 'order animal disagrees with visit ' || v.id AS detail,"
            " s.branch_id AS branch_id FROM lab_orders o"
            " JOIN visits v ON v.id = o.visit_id"
            " JOIN staff s ON s.id = o.ordered_by"
            " WHERE v.animal_id != o.animal_id"
            " AND (:branch_id IS NULL OR s.branch_id = :branch_id) ORDER BY o.id"
        ),
    ),
    CheckSpec(
        code="lab_order_stale",
        severity="warning",
        entity="lab_order",
        description="Lab orders unresulted 14 days after ordering",
        branch_scoped=True,
        sql=(
            "SELECT o.id AS entity_id,"
            " o.test_name || ' ordered ' || o.ordered_at || ' still ' || o.status AS detail,"
            " s.branch_id AS branch_id FROM lab_orders o"
            " JOIN staff s ON s.id = o.ordered_by"
            " WHERE o.status IN ('ordered', 'collected') AND o.ordered_at < :lab_before"
            " AND (:branch_id IS NULL OR s.branch_id = :branch_id) ORDER BY o.id"
        ),
    ),
    CheckSpec(
        code="surgery_scheduled_past",
        severity="warning",
        entity="surgery_case",
        description="Surgery cases still scheduled after their start time",
        branch_scoped=True,
        sql=(
            "SELECT c.id AS entity_id,"
            " 'scheduled case started ' || c.starts_at || ' with no outcome' AS detail,"
            " r.branch_id AS branch_id FROM surgery_cases c"
            " JOIN rooms r ON r.id = c.theatre_room_id"
            " WHERE c.status = 'scheduled' AND c.starts_at < :now"
            " AND (:branch_id IS NULL OR r.branch_id = :branch_id) ORDER BY c.id"
        ),
    ),
    CheckSpec(
        code="surgery_case_stale_active",
        severity="warning",
        entity="surgery_case",
        description="Admitted/in-progress/recovery cases past their end time",
        branch_scoped=True,
        sql=(
            "SELECT c.id AS entity_id,"
            " 'case ' || c.status || ' past its end ' || c.ends_at AS detail,"
            " r.branch_id AS branch_id FROM surgery_cases c"
            " JOIN rooms r ON r.id = c.theatre_room_id"
            " WHERE c.status IN ('admitted', 'anaesthetised', 'in_progress', 'recovery')"
            " AND c.ends_at < :now"
            " AND (:branch_id IS NULL OR r.branch_id = :branch_id) ORDER BY c.id"
        ),
    ),
    CheckSpec(
        code="surgery_follow_up_mismatch",
        severity="error",
        entity="surgery_case",
        description="Follow-up appointment for another animal or before the case ends",
        branch_scoped=True,
        sql=(
            "SELECT c.id AS entity_id,"
            " 'follow-up appointment ' || ap.id"
            " || ' disagrees with the case animal or timing' AS detail,"
            " r.branch_id AS branch_id FROM surgery_cases c"
            " JOIN appointments ap ON ap.id = c.follow_up_appointment_id"
            " JOIN rooms r ON r.id = c.theatre_room_id"
            " WHERE (ap.animal_id != c.animal_id OR ap.starts_at < c.ends_at)"
            " AND (:branch_id IS NULL OR r.branch_id = :branch_id) ORDER BY c.id"
        ),
    ),
    CheckSpec(
        code="care_plan_overdue",
        severity="warning",
        entity="care_plan",
        description="Active care plans past their next due date",
        sql=(
            "SELECT id AS entity_id,"
            " name || ' was due ' || next_due_on AS detail, NULL AS branch_id"
            " FROM care_plans WHERE status = 'active' AND next_due_on < :today"
            " AND :branch_id IS NULL ORDER BY id"
        ),
    ),
    CheckSpec(
        code="care_plan_event_link_mismatch",
        severity="error",
        entity="care_plan_event",
        description="Care-plan events linked to another animal's visit or vaccination",
        sql=(
            "SELECT e.id AS entity_id,"
            " 'event link disagrees with plan animal ' || p.animal_id AS detail,"
            " NULL AS branch_id FROM care_plan_events e"
            " JOIN care_plans p ON p.id = e.plan_id"
            " LEFT JOIN visits v ON v.id = e.visit_id"
            " LEFT JOIN vaccinations vac ON vac.id = e.vaccination_id"
            " WHERE ((v.id IS NOT NULL AND v.animal_id != p.animal_id)"
            " OR (vac.id IS NOT NULL AND vac.animal_id != p.animal_id))"
            " AND :branch_id IS NULL ORDER BY e.id"
        ),
    ),
    CheckSpec(
        code="animal_weight_stale",
        severity="warning",
        entity="animal",
        description="Recorded weight older than a year (dose-safety risk)",
        sql=(
            "SELECT a.id AS entity_id,"
            " 'weight ' || a.weight_grams || 'g last recorded '"
            " || COALESCE((SELECT MAX(v.started_at) FROM visits v"
            "              WHERE v.animal_id = a.id AND v.weight_grams IS NOT NULL),"
            "             a.created_at) AS detail, NULL AS branch_id"
            " FROM animals a WHERE a.weight_grams IS NOT NULL"
            " AND COALESCE((SELECT MAX(v.started_at) FROM visits v"
            "               WHERE v.animal_id = a.id AND v.weight_grams IS NOT NULL),"
            "              a.created_at) < :weight_before"
            " AND :branch_id IS NULL ORDER BY a.id"
        ),
    ),
    CheckSpec(
        code="vaccination_overdue",
        severity="warning",
        entity="vaccination",
        description="Latest-dose boosters past their due date",
        probe=_vaccination_overdue,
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
