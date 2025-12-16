"""Typed dental result shapes; see ``vetora.results`` for the contract.

Keys mirror the chart, finding and treatment SELECT lists plus the
computed shapes presented beside them: a chart with its findings, an
overdue treatment's ``days_overdue`` and the per-animal summary. The
converters below are built by ``row_converter`` for the stored shapes.
"""

from __future__ import annotations

from typing import TypedDict

from vetora.common import row_converter
from vetora.results import AuditedResult


class _AuditedRecord(AuditedResult):
    """The identity and audit stamp every stored dental row carries."""

    id: int


class _AnimalRecord(_AuditedRecord):
    animal_id: int
    animal_name: str
    notes: str | None


class DentalChart(_AnimalRecord):
    visit_id: int | None
    examined_by: int
    examined_by_name: str
    examined_on: str
    overall_grade: int


class ToothFinding(_AuditedRecord):
    chart_id: int
    tooth_code: str
    finding: str
    severity: int
    note: str | None


class DentalChartDetail(TypedDict):
    chart: DentalChart
    findings: list[ToothFinding]


class DentalTreatment(_AnimalRecord):
    chart_id: int | None
    tooth_code: str | None
    procedure: str
    status: str
    price_code: str | None
    planned_on: str
    done_on: str | None
    performed_by: int | None
    performed_by_name: str | None
    anaesthesia_case_id: int | None


class OverdueDentalTreatment(DentalTreatment):
    """A pending treatment past its planned date, naming by how much."""

    days_overdue: int


class DentalSummary(TypedDict):
    animal_id: int
    animal_name: str
    charts: int
    latest_chart: DentalChart | None
    teeth_charted: int
    finding_counts: dict[str, int]
    pending_treatments: int
    overdue_treatments: int
    done_treatments: int


dental_chart_from_row = row_converter(DentalChart)
tooth_finding_from_row = row_converter(ToothFinding)
dental_treatment_from_row = row_converter(DentalTreatment)
