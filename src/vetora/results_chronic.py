"""Typed chronic-care result shapes; see ``vetora.results``.

Keys mirror the condition, reading, schedule, adherence and flare
SELECT lists plus the derived shapes presented beside them: a
reading's ``in_target`` flag, a review-due condition's
``days_overdue``, the adherence report and the per-animal summary.
Converters are built by ``row_converter`` except the reading's,
which derives ``in_target`` from the joined target range.
"""

from __future__ import annotations

import sqlite3
from typing import TypedDict, cast

from vetora.common import bool_fields, row_converter


class ChronicCondition(TypedDict):
    id: int
    animal_id: int
    animal_name: str
    condition_code: str
    label: str | None
    diagnosed_on: str
    diagnosed_by: int
    diagnosed_by_name: str
    stage: str | None
    status: str
    status_reason: str | None
    status_on: str | None
    target_metric: str | None
    target_unit: str | None
    target_low_milli: int | None
    target_high_milli: int | None
    review_interval_days: int
    next_review_on: str
    notes: str | None
    created_by: str
    created_at: str


class ReviewDueCondition(ChronicCondition):
    """An open condition whose review date has arrived or passed."""

    days_overdue: int


class _ConditionRecord(TypedDict):
    """The identity every condition child row carries."""

    id: int
    condition_id: int
    recorded_by: str
    created_at: str


class MonitoringReading(_ConditionRecord):
    metric: str
    value_milli: int
    unit: str
    recorded_at: str
    source: str
    lab_order_id: int | None
    in_target: bool | None


class MedicationSchedule(TypedDict):
    id: int
    condition_id: int
    medicine_id: int | None
    drug_name: str
    dose_text: str
    frequency_per_day: int
    starts_on: str
    ends_on: str | None
    status: str
    prescribed_by: int
    prescribed_by_name: str
    created_by: str
    created_at: str


class AdherenceLog(TypedDict):
    id: int
    schedule_id: int
    due_on: str
    taken: bool
    recorded_by: str
    recorded_at: str
    note: str | None


class AdherenceReport(TypedDict):
    schedule_id: int
    condition_id: int
    drug_name: str
    from_on: str
    to_on: str
    logged_days: int
    taken_days: int
    missed_days: int
    adherence_percent: float | None
    missed_streak: int


class FlareEpisode(_ConditionRecord):
    started_on: str
    ended_on: str | None
    severity: str
    signs: str
    treatment_notes: str | None


class ChronicConditionDetail(TypedDict):
    condition: ChronicCondition
    latest_readings: list[MonitoringReading]
    schedules: list[MedicationSchedule]
    flares: list[FlareEpisode]


class ConditionSummary(TypedDict):
    condition: ChronicCondition
    latest_readings: list[MonitoringReading]
    readings: int
    in_target_percent: float | None
    adherence_percent: float | None
    open_flares: int
    review_overdue_days: int


class ChronicSummary(TypedDict):
    animal_id: int
    animal_name: str
    as_of: str
    conditions: list[ConditionSummary]


def reading_from_row(row: sqlite3.Row) -> MonitoringReading:
    """One reading with ``in_target`` derived from its target range.

    The SELECT joins the condition's target columns under ``_target_*``
    names; the flag is true/false only when the reading is the target
    metric in the target unit, and ``None`` when no comparison is
    meaningful - a creatinine reading is not judged against a glucose
    range, and mmol/L is never silently compared with mg/dL bounds.
    """
    result = bool_fields(row)
    low = result.pop("_target_low_milli")
    high = result.pop("_target_high_milli")
    target_metric = result.pop("_target_metric")
    target_unit = result.pop("_target_unit")
    comparable = (
        result["metric"] == target_metric and result["unit"] == target_unit and low is not None
    )
    result["in_target"] = low <= result["value_milli"] <= high if comparable else None
    return cast(MonitoringReading, result)


condition_from_row = row_converter(ChronicCondition)
schedule_from_row = row_converter(MedicationSchedule)
adherence_from_row = row_converter(AdherenceLog, "taken")
flare_from_row = row_converter(FlareEpisode)
