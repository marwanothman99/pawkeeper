"""Data-quality checks over boarding, rota and the reminder outbox.

These are the operational leftovers a practice accumulates: animals
still boarded past checkout, published shifts nobody completed,
reminders that were due and never sent. The reminder entity check
covers the one polymorphic reference in the schema, which no foreign
key can guard.
"""

from __future__ import annotations

from vetora.quality_types import CheckSpec

CHECKS: tuple[CheckSpec, ...] = (
    CheckSpec(
        code="boarding_past_checkout_active",
        severity="warning",
        entity="boarding_stay",
        description="Boarding stays still active after their checkout time",
        branch_scoped=True,
        sql=(
            "SELECT b.id AS entity_id,"
            " 'stay ' || b.status || ' past checkout ' || b.ends_at AS detail,"
            " k.branch_id AS branch_id FROM boarding_stays b"
            " JOIN kennels k ON k.id = b.kennel_id"
            " WHERE b.status IN ('reserved', 'checked_in') AND b.ends_at < :now"
            " AND (:branch_id IS NULL OR k.branch_id = :branch_id) ORDER BY b.id"
        ),
    ),
    CheckSpec(
        code="boarding_kennel_over_capacity",
        severity="error",
        entity="boarding_stay",
        description="Overlapping active stays exceed the kennel capacity",
        branch_scoped=True,
        sql=(
            "SELECT b.id AS entity_id,"
            " 'kennel ' || k.name || ' capacity ' || k.capacity"
            " || ' exceeded by overlapping stays' AS detail,"
            " k.branch_id AS branch_id FROM boarding_stays b"
            " JOIN kennels k ON k.id = b.kennel_id"
            " WHERE b.status IN ('reserved', 'checked_in')"
            " AND (:branch_id IS NULL OR k.branch_id = :branch_id)"
            " AND (SELECT COUNT(*) FROM boarding_stays other"
            "      WHERE other.kennel_id = b.kennel_id"
            "      AND other.status IN ('reserved', 'checked_in')"
            "      AND other.starts_at < b.ends_at AND b.starts_at < other.ends_at)"
            "     > k.capacity"
            " ORDER BY b.id"
        ),
    ),
    CheckSpec(
        code="rota_shift_published_past",
        severity="info",
        entity="shift",
        description="Published shifts in the past never marked completed",
        branch_scoped=True,
        sql=(
            "SELECT id AS entity_id,"
            " 'published shift ended ' || ends_at || ' not completed' AS detail,"
            " branch_id FROM shifts"
            " WHERE status = 'published' AND ends_at < :now"
            " AND (:branch_id IS NULL OR branch_id = :branch_id) ORDER BY id"
        ),
    ),
    CheckSpec(
        code="shift_overlap_same_staff",
        severity="error",
        entity="shift",
        description="Overlapping planned/published shifts for one staff member",
        branch_scoped=True,
        sql=(
            "SELECT a.id AS entity_id,"
            " 'overlaps shift ' || b.id || ' for staff ' || a.staff_id AS detail,"
            " a.branch_id AS branch_id FROM shifts a"
            " JOIN shifts b ON b.id > a.id AND b.staff_id = a.staff_id"
            " AND a.starts_at < b.ends_at AND b.starts_at < a.ends_at"
            " WHERE a.status IN ('planned', 'published')"
            " AND b.status IN ('planned', 'published')"
            " AND (:branch_id IS NULL OR a.branch_id = :branch_id)"
            " ORDER BY a.id, b.id"
        ),
    ),
    CheckSpec(
        code="reminder_overdue_unsent",
        severity="warning",
        entity="reminder",
        description="Pending reminders past their due time, never sent",
        repairable=True,
        sql=(
            "SELECT id AS entity_id,"
            " kind || ' reminder due ' || due_at || ' still pending' AS detail,"
            " NULL AS branch_id FROM reminders"
            " WHERE status = 'pending' AND due_at < :now AND :branch_id IS NULL"
            " ORDER BY id"
        ),
    ),
    CheckSpec(
        code="reminder_entity_missing",
        severity="error",
        entity="reminder",
        description="Reminders naming an entity that no longer exists",
        sql=(
            "SELECT r.id AS entity_id,"
            " 'reminder names missing ' || r.entity || ' ' || r.entity_id AS detail,"
            " NULL AS branch_id FROM reminders r WHERE :branch_id IS NULL AND ("
            " (r.entity = 'appointment' AND NOT EXISTS"
            "   (SELECT 1 FROM appointments x WHERE x.id = r.entity_id))"
            " OR (r.entity = 'care_plan' AND NOT EXISTS"
            "   (SELECT 1 FROM care_plans x WHERE x.id = r.entity_id))"
            " OR (r.entity = 'invoice' AND NOT EXISTS"
            "   (SELECT 1 FROM invoices x WHERE x.id = r.entity_id))"
            " OR (r.entity = 'lab_result' AND NOT EXISTS"
            "   (SELECT 1 FROM lab_results x WHERE x.id = r.entity_id))"
            " OR (r.entity = 'policy' AND NOT EXISTS"
            "   (SELECT 1 FROM policies x WHERE x.id = r.entity_id))"
            " OR (r.entity = 'surgery_case' AND NOT EXISTS"
            "   (SELECT 1 FROM surgery_cases x WHERE x.id = r.entity_id))"
            " OR (r.entity = 'vaccination' AND NOT EXISTS"
            "   (SELECT 1 FROM vaccinations x WHERE x.id = r.entity_id))"
            " OR r.entity NOT IN ('appointment', 'care_plan', 'invoice', 'lab_result',"
            "                     'policy', 'surgery_case', 'vaccination', 'custom'))"
            " ORDER BY r.id"
        ),
    ),
    CheckSpec(
        code="waitlist_waiting_past_window",
        severity="info",
        entity="waitlist_entry",
        description="Waitlist entries still waiting after their window closed",
        branch_scoped=True,
        repairable=True,
        sql=(
            "SELECT w.id AS entity_id,"
            " 'waiting entry window closed ' || w.latest_at AS detail,"
            " r.branch_id AS branch_id FROM waitlist_entries w"
            " LEFT JOIN rooms r ON r.id = w.room_id"
            " WHERE w.status = 'waiting' AND w.latest_at < :now"
            " AND (:branch_id IS NULL OR r.branch_id = :branch_id) ORDER BY w.id"
        ),
    ),
)
