"""Typed diagnostic imaging result shapes; see ``pawkeeper.results``.

Keys mirror the study, report and measurement SELECT lists plus the
derived shapes presented beside them: a study's formatted ``fee``
twin (null when no fee was quoted), its report head (``report_id``,
``reported_at``, ``critical``, ``critical_communicated`` - false
when no report exists yet, with ``report_id`` null saying so), an
overdue study's ``days_overdue``, the turnaround averages/medians
(null when no study in the modality has reached that step), and the
per-modality/per-branch summary counts with their fee totals.
Converters present 0/1 flags as booleans and derive the money
twins; summary converters derive theirs.
"""

from __future__ import annotations

import sqlite3
from typing import TypedDict, cast

from pawkeeper.common import bool_fields, row_converter
from pawkeeper.money import add_formatted_cents, format_cents
from pawkeeper.results import (
    AnimalOwnerBranchResult,
    AuditedResult,
    BranchResult,
    DaysOverdueResult,
    NotesResult,
)


class _ModalityResult(TypedDict):
    modality: str


class ImagingStudy(AnimalOwnerBranchResult, AuditedResult, _ModalityResult, NotesResult):
    visit_id: int | None
    body_region: str
    indication: str
    priority: str
    status: str
    requested_by: int
    requested_by_name: str
    requested_at: str
    scheduled_at: str | None
    performed_by: int | None
    performed_by_name: str | None
    performed_at: str | None
    sedation_type: str
    sedation_notes: str | None
    external_referral: bool
    external_provider: str | None
    fee_cents: int | None
    fee: str | None
    cancel_reason: str | None
    cancelled_at: str | None
    report_id: int | None
    reported_at: str | None
    critical: bool
    critical_communicated: bool
    measurement_count: int


class ImagingReport(AuditedResult):
    id: int
    study_id: int
    reporter_id: int
    reporter_name: str
    reported_at: str
    findings: str
    impression: str
    recommendation: str | None
    critical: bool
    critical_communicated_to: str | None
    critical_communicated_at: str | None


class ImagingMeasurement(AuditedResult):
    id: int
    study_id: int
    label: str
    value: float
    unit: str
    recorded_by: int
    recorded_by_name: str
    recorded_at: str


class ImagingStudyDetail(TypedDict):
    study: ImagingStudy
    report: ImagingReport | None
    measurements: list[ImagingMeasurement]


class OverdueImagingStudy(ImagingStudy, DaysOverdueResult):
    """A performed study still awaiting its report past the window."""


class CriticalUncommunicated(ImagingStudy, DaysOverdueResult):
    """A critical report nobody has been told about yet."""

    reporter_id: int
    reporter_name: str
    findings: str
    impression: str


class ImagingTurnaround(_ModalityResult):
    studies: int
    performed: int
    reported: int
    avg_request_to_performed_minutes: float | None
    median_request_to_performed_minutes: float | None
    avg_performed_to_reported_minutes: float | None
    median_performed_to_reported_minutes: float | None


class _ImagingCounts(TypedDict):
    """The status/critical/fee counts both summaries present."""

    studies: int
    requested: int
    scheduled: int
    performed: int
    reported: int
    closed: int
    cancelled: int
    critical_reports: int
    unreported: int
    fees_cents: int
    fees: str


class ModalityImagingSummary(_ImagingCounts, _ModalityResult):
    """Study counts and fees for one modality."""


class BranchImagingSummary(_ImagingCounts, BranchResult):
    branch_name: str


def study_from_row(row: sqlite3.Row) -> ImagingStudy:
    result = bool_fields(row, "external_referral", "critical", "critical_communicated")
    fee = result["fee_cents"]
    result["fee"] = format_cents(int(fee)) if fee is not None else None
    return cast(ImagingStudy, result)


report_from_row = row_converter(ImagingReport, "critical")
measurement_from_row = row_converter(ImagingMeasurement)
turnaround_from_row = row_converter(ImagingTurnaround)


def modality_summary_from_row(row: sqlite3.Row) -> ModalityImagingSummary:
    return cast(ModalityImagingSummary, add_formatted_cents(dict(row), "fees_cents"))


def branch_summary_from_row(row: sqlite3.Row) -> BranchImagingSummary:
    return cast(BranchImagingSummary, add_formatted_cents(dict(row), "fees_cents"))
