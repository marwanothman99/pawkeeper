"""Data-quality checks over lab, surgery and continuing care.

Surgery and lab work that never reached an outcome, care plans past
due, weights too old to dose from safely, overdue boosters - reusing
the vaccination report's latest-dose rule through a probe so the two
lists can never disagree - and open bookings still ahead for
deceased animals, reusing the death reporting list the same way:
recording a death never auto-cancels, so these wait for an explicit
operator cancellation.
"""

from __future__ import annotations

from datetime import timedelta

from vetora.end_of_life_reporting import future_bookings
from vetora.quality_types import CheckSpec, ProbeFinding, QualityContext
from vetora.store import Store
from vetora.vaccinations import vaccinations_due
from vetora.validation import format_instant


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


def _deceased_future_bookings(store: Store, context: QualityContext) -> list[ProbeFinding]:
    """Reuse the future-bookings list instead of re-deriving it in SQL."""
    return [
        (
            row["booking_kind"],
            row["booking_id"],
            f"{row['booking_kind']} for {row['animal_name']} starts {row['starts_at']}"
            f" after the animal's {row['manner']} death {row['died_at']};"
            " cancel it explicitly if it is no longer needed",
            row["branch_id"],
        )
        for row in future_bookings(store, as_of=format_instant(context.as_of), limit=None)
        if context.branch_id is None or row["branch_id"] == context.branch_id
    ]


CHECKS: tuple[CheckSpec, ...] = (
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
        code="imaging_visit_mismatch",
        severity="error",
        entity="imaging_study",
        description="Imaging studies linked to a visit for a different animal",
        branch_scoped=True,
        sql=(
            "SELECT s.id AS entity_id,"
            " 'study animal disagrees with visit ' || v.id AS detail,"
            " s.branch_id AS branch_id FROM imaging_studies s"
            " JOIN visits v ON v.id = s.visit_id"
            " WHERE v.animal_id != s.animal_id"
            " AND (:branch_id IS NULL OR s.branch_id = :branch_id) ORDER BY s.id"
        ),
    ),
    CheckSpec(
        code="imaging_unreported_overdue",
        severity="warning",
        entity="imaging_study",
        description="Imaging studies performed more than two days ago without a report",
        branch_scoped=True,
        sql=(
            "SELECT s.id AS entity_id,"
            " s.modality || ' study performed ' || s.performed_at"
            " || ' still unreported' AS detail,"
            " s.branch_id AS branch_id FROM imaging_studies s"
            " WHERE s.status = 'performed' AND s.performed_at < :imaging_before"
            " AND (:branch_id IS NULL OR s.branch_id = :branch_id) ORDER BY s.id"
        ),
    ),
    CheckSpec(
        code="imaging_critical_uncommunicated",
        severity="error",
        entity="imaging_study",
        description="Critical imaging findings not yet communicated",
        branch_scoped=True,
        sql=(
            "SELECT s.id AS entity_id,"
            " 'critical ' || s.modality || ' report at ' || r.reported_at"
            " || ' not communicated' AS detail,"
            " s.branch_id AS branch_id FROM imaging_studies s"
            " JOIN imaging_reports r ON r.study_id = s.id"
            " WHERE r.critical = 1 AND r.critical_communicated_at IS NULL"
            " AND r.reported_at <= :now"
            " AND (:branch_id IS NULL OR s.branch_id = :branch_id) ORDER BY s.id"
        ),
    ),
    CheckSpec(
        code="triage_reassessment_overdue",
        severity="error",
        entity="triage_assessment",
        description="Triage assessments undispositioned past their reassessment target",
        branch_scoped=True,
        sql=(
            "SELECT t.id AS entity_id,"
            " 'category ' || t.category || ' assessment at ' || t.assessed_at"
            " || ' still undispositioned' AS detail,"
            " t.branch_id AS branch_id FROM triage_assessments t"
            " WHERE t.disposition IS NULL"
            " AND strftime('%Y-%m-%dT%H:%M:%SZ', t.assessed_at,"
            "   '+' || json_extract(:triage_targets,"
            "     '$[' || (t.category - 1) || ']') || ' minutes') < :now"
            " AND (:branch_id IS NULL OR t.branch_id = :branch_id) ORDER BY t.id"
        ),
    ),
    CheckSpec(
        code="triage_admission_mismatch",
        severity="error",
        entity="triage_assessment",
        description="Triage assessments linked to an admission for a different animal",
        branch_scoped=True,
        sql=(
            "SELECT t.id AS entity_id,"
            " 'assessment animal disagrees with admission ' || a.id AS detail,"
            " t.branch_id AS branch_id FROM triage_assessments t"
            " JOIN admissions a ON a.id = t.admission_id"
            " WHERE a.animal_id != t.animal_id"
            " AND (:branch_id IS NULL OR t.branch_id = :branch_id) ORDER BY t.id"
        ),
    ),
    CheckSpec(
        code="monitoring_observation_overdue",
        severity="warning",
        entity="monitoring_chart",
        description="Active monitoring charts past their observation interval",
        branch_scoped=True,
        sql=(
            "SELECT c.id AS entity_id,"
            " 'chart every ' || c.interval_minutes || ' minutes, last observed '"
            " || COALESCE((SELECT MAX(m.observed_at) FROM monitoring_observations m"
            "              WHERE m.chart_id = c.id), c.started_at) AS detail,"
            " c.branch_id AS branch_id FROM monitoring_charts c"
            " WHERE c.status = 'active'"
            " AND strftime('%Y-%m-%dT%H:%M:%SZ',"
            "   COALESCE((SELECT MAX(m.observed_at) FROM monitoring_observations m"
            "             WHERE m.chart_id = c.id), c.started_at),"
            "   '+' || c.interval_minutes || ' minutes') < :now"
            " AND (:branch_id IS NULL OR c.branch_id = :branch_id) ORDER BY c.id"
        ),
    ),
    CheckSpec(
        code="monitoring_chart_admission_closed",
        severity="warning",
        entity="monitoring_chart",
        description="Active monitoring charts whose admission has left the ward",
        branch_scoped=True,
        sql=(
            "SELECT c.id AS entity_id,"
            " 'admission ' || a.id || ' is ' || a.status"
            " || ' but the chart is still active' AS detail,"
            " c.branch_id AS branch_id FROM monitoring_charts c"
            " JOIN admissions a ON a.id = c.admission_id"
            " WHERE c.status = 'active'"
            " AND a.status NOT IN ('admitted', 'stable', 'critical')"
            " AND (:branch_id IS NULL OR c.branch_id = :branch_id) ORDER BY c.id"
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
        code="deceased_future_booking",
        severity="warning",
        entity="booking",
        description="Open future bookings for deceased animals awaiting explicit cancellation",
        branch_scoped=True,
        probe=_deceased_future_bookings,
    ),
    CheckSpec(
        code="vaccination_overdue",
        severity="warning",
        entity="vaccination",
        description="Latest-dose boosters past their due date",
        probe=_vaccination_overdue,
    ),
)
