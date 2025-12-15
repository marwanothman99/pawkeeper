"""Typed nutrition result shapes; see ``vetora.results`` for the contract.

Keys mirror the plan, weight-entry and review SELECT lists plus
the computed shapes presented beside them: plan progress and an
overdue review's ``days_overdue``. The converters below are built by
``row_converter`` for the three stored shapes.
"""

from __future__ import annotations

from typing import TypedDict

from vetora.common import row_converter
from vetora.results import AuditedResult


class NutritionPlan(AuditedResult):
    id: int
    animal_id: int
    animal_name: str
    owner_id: int
    owner_name: str
    owner_email: str
    veterinarian_id: int
    veterinarian_name: str
    goal: str
    start_weight_grams: int
    target_weight_grams: int
    daily_kcal: int
    food_name: str
    grams_per_day: int
    starts_on: str
    review_on: str
    status: str
    closed_by: str | None
    closed_at: str | None
    closed_reason: str | None


class OverdueReview(NutritionPlan):
    """An active plan past its review date, naming by how much."""

    days_overdue: int


class WeightEntry(TypedDict):
    id: int
    animal_id: int
    animal_name: str
    plan_id: int | None
    recorded_on: str
    weight_grams: int
    body_condition_score: int | None
    recorded_by: str
    source: str
    visit_id: int | None
    created_at: str


class PlanReview(TypedDict):
    id: int
    plan_id: int
    reviewed_on: str
    reviewer_id: int
    reviewer_name: str
    decision: str
    new_daily_kcal: int | None
    next_review_on: str | None
    notes: str | None
    created_at: str


class PlanReviewResult(TypedDict):
    plan: NutritionPlan
    review: PlanReview


class PlanProgress(TypedDict):
    plan_id: int
    animal_id: int
    animal_name: str
    goal: str
    status: str
    start_weight_grams: int
    target_weight_grams: int
    latest_weight_grams: int
    latest_recorded_on: str | None
    entries: int
    change_grams: int
    remaining_grams: int
    percent_of_goal: float | None
    weekly_rate_grams: float | None
    projected_target_on: str | None
    target_reached: bool
    daily_kcal: int
    review_on: str
    review_overdue: bool


nutrition_plan_from_row = row_converter(NutritionPlan)
weight_entry_from_row = row_converter(WeightEntry)
plan_review_from_row = row_converter(PlanReview)
