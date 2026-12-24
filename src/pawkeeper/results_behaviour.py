"""Typed behaviour and training result shapes; see ``pawkeeper.results``.

Keys mirror the assessment, plan, session and incident SELECT lists
plus the derived shapes presented beside them: an assessment trend's
per-dimension first/latest/min/max/average and change, a plan's
session count, average score and last session date, a progress
report's first-three and last-three averages with the least-squares
slope per session, an overdue plan's ``days_overdue``, and an
incident's ``open`` flag. The incident converter presents the 0/1
follow-up flag as a boolean; the rest are plain ``row_converter``
shapes.
"""

from __future__ import annotations

from typing import TypedDict

from pawkeeper.common import row_converter
from pawkeeper.results import AnimalRefResult, AuditedResult, DaysOverdueResult, NotesResult


class BehaviourAssessment(AuditedResult, NotesResult, AnimalRefResult):
    id: int
    species: str
    assessed_by: int
    assessed_by_name: str
    assessed_on: str
    context: str
    fear_score: int
    aggression_score: int
    anxiety_score: int
    sociability_score: int
    handling_score: int


class DimensionTrend(TypedDict):
    first: int | None
    latest: int | None
    minimum: int | None
    maximum: int | None
    average: float | None
    change: int | None


class BehaviourTrend(AnimalRefResult):
    species: str
    context: str | None
    assessments: int
    first_assessed_on: str | None
    latest_assessed_on: str | None
    fear: DimensionTrend
    aggression: DimensionTrend
    anxiety: DimensionTrend
    sociability: DimensionTrend
    handling: DimensionTrend


class TrainingPlan(AuditedResult, AnimalRefResult):
    id: int
    species: str
    trainer_id: int
    trainer_name: str
    goal: str
    method: str
    status: str
    starts_on: str
    review_on: str
    sessions: int
    average_score: float | None
    last_session_on: str | None


class OverdueTrainingPlan(TrainingPlan, DaysOverdueResult):
    """An open plan whose review date has arrived or passed."""


class TrainingSession(AuditedResult, NotesResult, AnimalRefResult):
    id: int
    plan_id: int
    goal: str
    session_on: str
    duration_minutes: int
    location: str | None
    exercises: str
    score: int
    trainer_id: int
    trainer_name: str


class TrainingProgress(AnimalRefResult):
    plan_id: int
    goal: str
    method: str
    status: str
    sessions: int
    total_minutes: int
    average_score: float | None
    first_three_average: float | None
    last_three_average: float | None
    improvement: float | None
    slope_per_session: float | None
    first_session_on: str | None
    last_session_on: str | None


class BehaviourIncident(AuditedResult, AnimalRefResult):
    id: int
    species: str
    occurred_at: str
    kind: str
    severity: int
    context: str | None
    reported_by: int
    reported_by_name: str
    follow_up_required: bool
    open: bool
    resolved_at: str | None
    resolved_by: int | None
    resolved_by_name: str | None
    resolution: str | None


assessment_from_row = row_converter(BehaviourAssessment)
plan_from_row = row_converter(TrainingPlan)
session_from_row = row_converter(TrainingSession)
incident_from_row = row_converter(BehaviourIncident, "follow_up_required", "open")
