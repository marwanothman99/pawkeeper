"""Typed complaint, feedback and incident shapes; see ``vetora.results``.

A complaint carries its client's total complaint count and the
derived ``repeat_client`` flag beside it, so the work queue names
the clients who keep having to complain without a second query.
Money (the goodwill gesture) rides as integer cents plus the
formatted twin, ``None`` until closing agrees one. Feedback
summaries carry the SQL-derived NPS (promoters minus detractors
as a percentage of scored surveys, ``None`` when none scored) and
the rating average rounded to two places, ``None`` for a branch
or source with no surveys yet - zero rows, never missing rows.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any, TypedDict, cast

from vetora.common import row_converter
from vetora.money import format_cents
from vetora.results import AuditedResult, BranchResult, DaysOverdueResult

# A client at or above this many complaints, ever, is flagged on
# every complaint of theirs and named by the repeat-clients report.
REPEAT_COMPLAINT_THRESHOLD = 3


class _ClientAnimalResult(AuditedResult, BranchResult):
    """The client and optional animal a complaint or survey names."""

    id: int
    owner_id: int
    owner_name: str
    animal_id: int | None
    animal_name: str | None


class Complaint(_ClientAnimalResult):
    received_at: str
    channel: str
    category: str
    severity: str
    description: str
    status: str
    assigned_to: int | None
    assigned_name: str | None
    acknowledgement_due_at: str
    acknowledged_at: str | None
    response_due_at: str
    responded_at: str | None
    escalated_at: str | None
    resolution: str | None
    goodwill_cents: int | None
    goodwill: str | None
    owner_complaint_count: int
    repeat_client: bool


class OverdueComplaint(Complaint, DaysOverdueResult):
    """A complaint past its acknowledgement or response due date."""


class EscalatedComplaint(Complaint):
    """An escalated complaint and how long it has sat escalated."""

    days_escalated: int


class RepeatComplaintClient(TypedDict):
    owner_id: int
    owner_name: str
    complaints: int
    open_complaints: int
    escalated_complaints: int
    latest_received_at: str


class _ComplaintCounts(TypedDict):
    complaints: int
    open_complaints: int
    escalated: int
    closed: int
    goodwill_cents: int
    goodwill: str


class BranchComplaintSummary(_ComplaintCounts, BranchResult):
    received: int
    acknowledged: int
    investigating: int
    responded: int
    acknowledgement_overdue: int
    response_overdue: int


class BranchComplaintSla(TypedDict):
    branch_id: int
    branch_code: str
    branch_name: str
    complaints: int
    acknowledged: int
    acknowledged_within_sla: int
    acknowledgement_sla_pct: float | None
    avg_acknowledgement_hours: float | None
    responded: int
    responded_within_sla: int
    response_sla_pct: float | None
    avg_response_days: float | None
    ever_escalated: int
    escalation_pct: float | None
    closed: int
    goodwill_cents: int
    goodwill: str
    avg_goodwill_cents_per_closed: int | None


class BranchFeedbackDistribution(TypedDict):
    branch_id: int
    branch_code: str
    branch_name: str
    surveys: int
    rating_1: int
    rating_2: int
    rating_3: int
    rating_4: int
    rating_5: int
    unhappy_pct: float | None
    delighted_pct: float | None
    promoters: int
    passives: int
    detractors: int
    unscored: int


class ComplaintAssigneeWorkload(TypedDict):
    staff_id: int
    staff_name: str
    assigned: int
    open_complaints: int
    escalated: int
    acknowledgement_overdue: int
    response_overdue: int
    closed: int
    goodwill_cents: int
    goodwill: str
    oldest_open_received_at: str | None
    avg_response_days: float | None


class IncidentActionOwnerWorkload(TypedDict):
    staff_id: int
    staff_name: str
    actions: int
    open_actions: int
    overdue_actions: int
    completed: int
    completed_late: int
    on_time_pct: float | None
    avg_completion_offset_days: float | None
    next_due_on: str | None


class BranchIncidentReviewTimeliness(TypedDict):
    branch_id: int
    branch_code: str
    branch_name: str
    incidents: int
    reviewed: int
    reviewed_within_7d: int
    within_7d_pct: float | None
    avg_review_days: float | None
    severe_incidents: int
    severe_reviewed: int
    severe_avg_review_days: float | None
    oldest_unreviewed_at: str | None


class CategoryComplaintSummary(_ComplaintCounts):
    category: str


class SeverityComplaintSummary(_ComplaintCounts):
    severity: str


class FeedbackSurvey(_ClientAnimalResult):
    visit_reference: str | None
    rating: int
    nps_score: int | None
    comment: str | None
    submitted_at: str
    source: str


class _FeedbackCounts(TypedDict):
    surveys: int
    average_rating: float | None
    promoters: int
    passives: int
    detractors: int
    nps_responses: int
    nps: int | None


class BranchFeedbackSummary(_FeedbackCounts, BranchResult):
    pass


class SourceFeedbackSummary(_FeedbackCounts):
    source: str


class IncidentReport(AuditedResult, BranchResult):
    id: int
    reported_by: int
    reporter_name: str
    occurred_at: str
    incident_type: str
    harm_level: str
    animal_id: int | None
    animal_name: str | None
    description: str
    contributing_factors: str | None
    status: str
    reviewer_id: int | None
    reviewer_name: str | None
    reviewed_at: str | None
    review_notes: str | None
    open_actions: int


class UnreviewedIncident(IncidentReport):
    """An open incident and how long it has waited for review."""

    days_open: int


class IncidentAction(AuditedResult, BranchResult):
    id: int
    incident_id: int
    incident_type: str
    harm_level: str
    action: str
    owner_staff_id: int
    owner_name: str
    due_on: str
    completed_on: str | None
    status: str


class OverdueIncidentAction(IncidentAction, DaysOverdueResult):
    """An incomplete corrective action past its due date."""


class _IncidentCounts(TypedDict):
    incidents: int
    open_incidents: int
    reviewed: int
    actions_complete: int
    branches: int


class TypeIncidentSummary(_IncidentCounts):
    incident_type: str


class HarmIncidentSummary(_IncidentCounts):
    harm_level: str


class BranchIncidentSummary(BranchResult):
    incidents: int
    open_incidents: int
    severe_or_death: int
    unreviewed_over_7_days: int
    overdue_actions: int


def complaint_from_row(row: sqlite3.Row) -> Complaint:
    result = dict(row)
    cents = result["goodwill_cents"]
    result["goodwill"] = format_cents(int(cents)) if cents is not None else None
    result["repeat_client"] = int(result["owner_complaint_count"]) >= REPEAT_COMPLAINT_THRESHOLD
    return cast(Complaint, result)


def _derived(base: Callable[[sqlite3.Row], Any]) -> Callable[[sqlite3.Row], Any]:
    """A converter for a shape that only adds SQL-derived keys to
    its base shape: the base converter's derivation, unchanged."""
    return lambda row: base(row)


overdue_complaint_from_row: Callable[[sqlite3.Row], OverdueComplaint] = _derived(complaint_from_row)
escalated_complaint_from_row: Callable[[sqlite3.Row], EscalatedComplaint] = _derived(
    complaint_from_row
)


repeat_client_from_row = row_converter(RepeatComplaintClient)


def _goodwill(row: sqlite3.Row) -> dict[str, object]:
    result: dict[str, object] = dict(row)
    result["goodwill"] = format_cents(cast(int, result["goodwill_cents"]))
    return result


branch_complaint_summary_from_row: Callable[[sqlite3.Row], BranchComplaintSummary] = _derived(
    _goodwill
)
category_complaint_summary_from_row: Callable[[sqlite3.Row], CategoryComplaintSummary] = _derived(
    _goodwill
)
severity_complaint_summary_from_row: Callable[[sqlite3.Row], SeverityComplaintSummary] = _derived(
    _goodwill
)
branch_complaint_sla_from_row: Callable[[sqlite3.Row], BranchComplaintSla] = _derived(_goodwill)
branch_feedback_distribution_from_row = row_converter(BranchFeedbackDistribution)
assignee_workload_from_row: Callable[[sqlite3.Row], ComplaintAssigneeWorkload] = _derived(_goodwill)
action_owner_workload_from_row = row_converter(IncidentActionOwnerWorkload)
review_timeliness_from_row = row_converter(BranchIncidentReviewTimeliness)


feedback_survey_from_row = row_converter(FeedbackSurvey)


def _feedback_counts(row: sqlite3.Row) -> dict[str, object]:
    result: dict[str, object] = dict(row)
    average = result["average_rating"]
    result["average_rating"] = round(cast(float, average), 2) if average is not None else None
    score = result["nps"]
    result["nps"] = int(cast(float, score)) if score is not None else None
    return result


branch_feedback_summary_from_row: Callable[[sqlite3.Row], BranchFeedbackSummary] = _derived(
    _feedback_counts
)
source_feedback_summary_from_row: Callable[[sqlite3.Row], SourceFeedbackSummary] = _derived(
    _feedback_counts
)


incident_report_from_row = row_converter(IncidentReport)


unreviewed_incident_from_row = row_converter(UnreviewedIncident)


incident_action_from_row = row_converter(IncidentAction)


overdue_action_from_row = row_converter(OverdueIncidentAction)


harm_summary_from_row = row_converter(HarmIncidentSummary)
type_summary_from_row = row_converter(TypeIncidentSummary)
branch_incident_summary_from_row = row_converter(BranchIncidentSummary)
