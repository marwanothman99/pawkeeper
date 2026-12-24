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

from pawkeeper.end_of_life_reporting import future_bookings
from pawkeeper.quality_types import (
    CheckSpec,
    ProbeFinding,
    QualityContext,
    branch_check,
    unscoped_check,
)
from pawkeeper.store import Store
from pawkeeper.vaccinations import vaccinations_due
from pawkeeper.validation import format_instant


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
    branch_check(
        "lab_order_visit_mismatch",
        "error",
        "lab_order",
        "Lab orders linked to a visit for a different animal",
        "SELECT o.id AS entity_id,"
        " 'order animal disagrees with visit ' || v.id AS detail,"
        " s.branch_id AS branch_id FROM lab_orders o"
        " JOIN visits v ON v.id = o.visit_id"
        " JOIN staff s ON s.id = o.ordered_by"
        " WHERE v.animal_id != o.animal_id",
        branch_column="s.branch_id",
        order="o.id",
    ),
    branch_check(
        "lab_order_stale",
        "warning",
        "lab_order",
        "Lab orders unresulted 14 days after ordering",
        "SELECT o.id AS entity_id,"
        " o.test_name || ' ordered ' || o.ordered_at || ' still ' || o.status AS detail,"
        " s.branch_id AS branch_id FROM lab_orders o"
        " JOIN staff s ON s.id = o.ordered_by"
        " WHERE o.status IN ('ordered', 'collected') AND o.ordered_at < :lab_before",
        branch_column="s.branch_id",
        order="o.id",
    ),
    branch_check(
        "imaging_visit_mismatch",
        "error",
        "imaging_study",
        "Imaging studies linked to a visit for a different animal",
        "SELECT s.id AS entity_id,"
        " 'study animal disagrees with visit ' || v.id AS detail,"
        " s.branch_id AS branch_id FROM imaging_studies s"
        " JOIN visits v ON v.id = s.visit_id"
        " WHERE v.animal_id != s.animal_id",
        branch_column="s.branch_id",
        order="s.id",
    ),
    branch_check(
        "imaging_unreported_overdue",
        "warning",
        "imaging_study",
        "Imaging studies performed more than two days ago without a report",
        "SELECT s.id AS entity_id,"
        " s.modality || ' study performed ' || s.performed_at"
        " || ' still unreported' AS detail,"
        " s.branch_id AS branch_id FROM imaging_studies s"
        " WHERE s.status = 'performed' AND s.performed_at < :imaging_before",
        branch_column="s.branch_id",
        order="s.id",
    ),
    branch_check(
        "imaging_critical_uncommunicated",
        "error",
        "imaging_study",
        "Critical imaging findings not yet communicated",
        "SELECT s.id AS entity_id,"
        " 'critical ' || s.modality || ' report at ' || r.reported_at"
        " || ' not communicated' AS detail,"
        " s.branch_id AS branch_id FROM imaging_studies s"
        " JOIN imaging_reports r ON r.study_id = s.id"
        " WHERE r.critical = 1 AND r.critical_communicated_at IS NULL"
        " AND r.reported_at <= :now",
        branch_column="s.branch_id",
        order="s.id",
    ),
    branch_check(
        "triage_reassessment_overdue",
        "error",
        "triage_assessment",
        "Triage assessments undispositioned past their reassessment target",
        "SELECT t.id AS entity_id,"
        " 'category ' || t.category || ' assessment at ' || t.assessed_at"
        " || ' still undispositioned' AS detail,"
        " t.branch_id AS branch_id FROM triage_assessments t"
        " WHERE t.disposition IS NULL"
        " AND strftime('%Y-%m-%dT%H:%M:%SZ', t.assessed_at,"
        "   '+' || json_extract(:triage_targets,"
        "     '$[' || (t.category - 1) || ']') || ' minutes') < :now",
        branch_column="t.branch_id",
        order="t.id",
    ),
    branch_check(
        "triage_admission_mismatch",
        "error",
        "triage_assessment",
        "Triage assessments linked to an admission for a different animal",
        "SELECT t.id AS entity_id,"
        " 'assessment animal disagrees with admission ' || a.id AS detail,"
        " t.branch_id AS branch_id FROM triage_assessments t"
        " JOIN admissions a ON a.id = t.admission_id"
        " WHERE a.animal_id != t.animal_id",
        branch_column="t.branch_id",
        order="t.id",
    ),
    branch_check(
        "monitoring_observation_overdue",
        "warning",
        "monitoring_chart",
        "Active monitoring charts past their observation interval",
        "SELECT c.id AS entity_id,"
        " 'chart every ' || c.interval_minutes || ' minutes, last observed '"
        " || COALESCE((SELECT MAX(m.observed_at) FROM monitoring_observations m"
        "              WHERE m.chart_id = c.id), c.started_at) AS detail,"
        " c.branch_id AS branch_id FROM monitoring_charts c"
        " WHERE c.status = 'active'"
        " AND strftime('%Y-%m-%dT%H:%M:%SZ',"
        "   COALESCE((SELECT MAX(m.observed_at) FROM monitoring_observations m"
        "             WHERE m.chart_id = c.id), c.started_at),"
        "   '+' || c.interval_minutes || ' minutes') < :now",
        branch_column="c.branch_id",
        order="c.id",
    ),
    branch_check(
        "monitoring_chart_admission_closed",
        "warning",
        "monitoring_chart",
        "Active monitoring charts whose admission has left the ward",
        "SELECT c.id AS entity_id,"
        " 'admission ' || a.id || ' is ' || a.status"
        " || ' but the chart is still active' AS detail,"
        " c.branch_id AS branch_id FROM monitoring_charts c"
        " JOIN admissions a ON a.id = c.admission_id"
        " WHERE c.status = 'active'"
        " AND a.status NOT IN ('admitted', 'stable', 'critical')",
        branch_column="c.branch_id",
        order="c.id",
    ),
    branch_check(
        "surgery_scheduled_past",
        "warning",
        "surgery_case",
        "Surgery cases still scheduled after their start time",
        "SELECT c.id AS entity_id,"
        " 'scheduled case started ' || c.starts_at || ' with no outcome' AS detail,"
        " r.branch_id AS branch_id FROM surgery_cases c"
        " JOIN rooms r ON r.id = c.theatre_room_id"
        " WHERE c.status = 'scheduled' AND c.starts_at < :now",
        branch_column="r.branch_id",
        order="c.id",
    ),
    branch_check(
        "surgery_case_stale_active",
        "warning",
        "surgery_case",
        "Admitted/in-progress/recovery cases past their end time",
        "SELECT c.id AS entity_id,"
        " 'case ' || c.status || ' past its end ' || c.ends_at AS detail,"
        " r.branch_id AS branch_id FROM surgery_cases c"
        " JOIN rooms r ON r.id = c.theatre_room_id"
        " WHERE c.status IN ('admitted', 'anaesthetised', 'in_progress', 'recovery')"
        " AND c.ends_at < :now",
        branch_column="r.branch_id",
        order="c.id",
    ),
    branch_check(
        "surgery_follow_up_mismatch",
        "error",
        "surgery_case",
        "Follow-up appointment for another animal or before the case ends",
        "SELECT c.id AS entity_id,"
        " 'follow-up appointment ' || ap.id"
        " || ' disagrees with the case animal or timing' AS detail,"
        " r.branch_id AS branch_id FROM surgery_cases c"
        " JOIN appointments ap ON ap.id = c.follow_up_appointment_id"
        " JOIN rooms r ON r.id = c.theatre_room_id"
        " WHERE (ap.animal_id != c.animal_id OR ap.starts_at < c.ends_at)",
        branch_column="r.branch_id",
        order="c.id",
    ),
    unscoped_check(
        "care_plan_overdue",
        "warning",
        "care_plan",
        "Active care plans past their next due date",
        "SELECT id AS entity_id,"
        " name || ' was due ' || next_due_on AS detail, NULL AS branch_id"
        " FROM care_plans WHERE status = 'active' AND next_due_on < :today",
        order="id",
    ),
    unscoped_check(
        "care_plan_event_link_mismatch",
        "error",
        "care_plan_event",
        "Care-plan events linked to another animal's visit or vaccination",
        "SELECT e.id AS entity_id,"
        " 'event link disagrees with plan animal ' || p.animal_id AS detail,"
        " NULL AS branch_id FROM care_plan_events e"
        " JOIN care_plans p ON p.id = e.plan_id"
        " LEFT JOIN visits v ON v.id = e.visit_id"
        " LEFT JOIN vaccinations vac ON vac.id = e.vaccination_id"
        " WHERE ((v.id IS NOT NULL AND v.animal_id != p.animal_id)"
        " OR (vac.id IS NOT NULL AND vac.animal_id != p.animal_id))",
        order="e.id",
    ),
    unscoped_check(
        "animal_weight_stale",
        "warning",
        "animal",
        "Recorded weight older than a year (dose-safety risk)",
        "SELECT a.id AS entity_id,"
        " 'weight ' || a.weight_grams || 'g last recorded '"
        " || COALESCE((SELECT MAX(v.started_at) FROM visits v"
        "              WHERE v.animal_id = a.id AND v.weight_grams IS NOT NULL),"
        "             a.created_at) AS detail, NULL AS branch_id"
        " FROM animals a WHERE a.weight_grams IS NOT NULL"
        " AND COALESCE((SELECT MAX(v.started_at) FROM visits v"
        "               WHERE v.animal_id = a.id AND v.weight_grams IS NOT NULL),"
        "              a.created_at) < :weight_before",
        order="a.id",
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
