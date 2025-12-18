"""Typed triage and critical-care result shapes; see ``vetora.results``.

Keys mirror the assessment, chart and observation SELECT lists plus
the derived shapes presented beside them: an assessment's category
colour and reassessment target, its temperature and capillary refill
time as exact decimal text beside the stored tenths, and the
red-flag consistency warnings (``red_flags`` / ``red_flag``) derived
from the vitals snapshot against the category - warnings surfaced
for review, never a refusal, because the assessor at the door may
know what the snapshot does not say. A chart carries its observation
count, latest observation and next due instant derived in SQL. The
trend shape is the shared ``metric_trend`` summary per parameter
with the deterioration verdict derived from first against latest.
"""

from __future__ import annotations

import sqlite3
from decimal import Decimal
from typing import TypedDict, cast

from vetora.common import bool_fields, row_converter
from vetora.results import AnimalOwnerBranchResult, AuditedResult, BranchResult
from vetora.validation import format_decimal, temperature_c_text

CATEGORY_COLOURS = {1: "red", 2: "orange", 3: "yellow", 4: "green", 5: "blue"}
# Minutes an undispositioned animal may wait before reassessment is
# overdue, by category: the scale's own targets, in one place so the
# overdue list, the quality check and the docs cite the same numbers.
REASSESSMENT_TARGET_MINUTES = {1: 15, 2: 30, 3: 60, 4: 120, 5: 240}


class TriageAssessment(AnimalOwnerBranchResult, AuditedResult):
    assessed_by: int
    assessed_by_name: str
    assessed_at: str
    presenting_complaint: str
    category: int
    category_colour: str
    reassessment_target_minutes: int
    heart_rate: int | None
    respiratory_rate: int | None
    temperature_tenths: int | None
    temperature_c: str | None
    mucous_membrane: str | None
    crt_tenths: int | None
    crt_seconds: str | None
    pain_score: int | None
    mentation: str | None
    disposition: str | None
    disposition_at: str | None
    admission_id: int | None
    death_record_id: int | None
    notes: str | None
    red_flags: list[str]
    red_flag: bool


class OverdueTriageAssessment(TriageAssessment):
    """An undispositioned assessment past its reassessment target."""

    reassessment_due_at: str
    minutes_overdue: int


class TriageCategorySummary(TypedDict):
    category: int
    category_colour: str
    reassessment_target_minutes: int
    assessments: int
    pending: int
    admitted: int
    treat_and_discharge: int
    referred: int
    euthanasia_discussed: int
    dead_on_arrival: int
    avg_disposition_minutes: float | None


class MonitoringChart(AnimalOwnerBranchResult, AuditedResult):
    admission_id: int | None
    started_by: int
    started_by_name: str
    started_at: str
    interval_minutes: int
    status: str
    closed_by: int | None
    closed_by_name: str | None
    closed_at: str | None
    close_reason: str | None
    notes: str | None
    observation_count: int
    last_observed_at: str | None
    next_due_at: str | None


class OverdueMonitoringChart(MonitoringChart):
    """An active chart whose next observation is past due."""

    minutes_overdue: int


class MonitoringObservation(AuditedResult):
    id: int
    chart_id: int
    observed_at: str
    observer_id: int
    observer_name: str
    heart_rate: int | None
    respiratory_rate: int | None
    temperature_tenths: int | None
    temperature_c: str | None
    spo2_percent: int | None
    systolic_bp: int | None
    diastolic_bp: int | None
    pain_score: int | None
    mentation: str | None
    notes: str | None


class MetricTrend(TypedDict):
    first: int | str | None
    latest: int | str | None
    min: int | str | None
    max: int | str | None
    avg: float | None
    count: int


class MonitoringTrend(TypedDict):
    chart_id: int
    observations: int
    latest_observed_at: str | None
    heart_rate: MetricTrend
    respiratory_rate: MetricTrend
    temperature_c: MetricTrend
    spo2_percent: MetricTrend
    systolic_bp: MetricTrend
    diastolic_bp: MetricTrend
    pain_score: MetricTrend
    deterioration: bool
    deterioration_reasons: list[str]


class MonitoringChartDetail(TypedDict):
    chart: MonitoringChart
    observations: list[MonitoringObservation]
    trend: MonitoringTrend


class BranchMonitoringSummary(BranchResult):
    branch_name: str
    charts: int
    active: int
    closed: int
    observations: int
    overdue: int


def _red_flags(result: dict[str, object]) -> list[str]:
    """Category/vitals consistency warnings for one assessment.

    Species-agnostic thresholds, deliberately coarse: they flag a
    snapshot that reads sicker than the category it was filed under
    (or a high-acuity category with no snapshot at all) for review.
    A dead-on-arrival assessment has no snapshot by design and is
    never flagged for lacking one.
    """
    category = int(str(result["category"]))
    flags: list[str] = []
    vitals = (
        result["heart_rate"],
        result["respiratory_rate"],
        result["temperature_tenths"],
        result["mucous_membrane"],
        result["crt_tenths"],
        result["pain_score"],
        result["mentation"],
    )
    if (
        category <= 2
        and result["disposition"] != "dead_on_arrival"
        and all(value is None for value in vitals)
    ):
        flags.append("high_acuity_without_vitals")
    heart_rate = result["heart_rate"]
    respiratory_rate = result["respiratory_rate"]
    temperature = result["temperature_tenths"]
    if category >= 4 and (
        (isinstance(heart_rate, int) and heart_rate >= 180)
        or (isinstance(respiratory_rate, int) and respiratory_rate >= 60)
        or (isinstance(temperature, int) and (temperature >= 405 or temperature <= 365))
    ):
        flags.append("vitals_suggest_higher_acuity")
    pain = result["pain_score"]
    if category >= 3 and isinstance(pain, int) and pain >= 8:
        flags.append("severe_pain_low_acuity")
    if category >= 3 and result["mentation"] in ("stuporous", "comatose"):
        flags.append("abnormal_mentation_low_acuity")
    crt = result["crt_tenths"]
    if category >= 3 and (
        result["mucous_membrane"] in ("pale", "cyanotic") or (isinstance(crt, int) and crt >= 30)
    ):
        flags.append("poor_perfusion_low_acuity")
    return flags


def assessment_from_row(row: sqlite3.Row) -> TriageAssessment:
    result = bool_fields(row)
    category = int(result["category"])
    result["category_colour"] = CATEGORY_COLOURS[category]
    result["reassessment_target_minutes"] = REASSESSMENT_TARGET_MINUTES[category]
    result["temperature_c"] = temperature_c_text(result["temperature_tenths"])
    crt = result["crt_tenths"]
    result["crt_seconds"] = format_decimal(Decimal(int(crt)) / 10) if crt else None
    result["red_flags"] = _red_flags(result)
    result["red_flag"] = bool(result["red_flags"])
    return cast(TriageAssessment, result)


def category_summary_from_row(row: sqlite3.Row) -> TriageCategorySummary:
    result = bool_fields(row)
    category = int(result["category"])
    result["category"] = category
    result["category_colour"] = CATEGORY_COLOURS[category]
    result["reassessment_target_minutes"] = REASSESSMENT_TARGET_MINUTES[category]
    average = result["avg_disposition_minutes"]
    result["avg_disposition_minutes"] = round(float(average), 2) if average is not None else None
    return cast(TriageCategorySummary, result)


chart_from_row = row_converter(MonitoringChart)
branch_summary_from_row = row_converter(BranchMonitoringSummary)


def observation_from_row(row: sqlite3.Row) -> MonitoringObservation:
    result = bool_fields(row)
    result["temperature_c"] = temperature_c_text(result["temperature_tenths"])
    return cast(MonitoringObservation, result)
