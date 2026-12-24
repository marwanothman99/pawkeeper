"""Typed preventive-wellness result shapes; see ``pawkeeper.results``.

Keys mirror the protocol, item, enrolment, check and treatment
SELECT lists plus the derived shapes presented beside them: an
overdue enrolment's and a due treatment's ``days_overdue``, the
protocol and check details with their checklist rows, and one
branch/species line of the compliance report. Converters are built
by ``row_converter`` with the 0/1 columns named as booleans.
"""

from __future__ import annotations

from typing import TypedDict

from pawkeeper.common import row_converter
from pawkeeper.results import (
    ActiveResult,
    AnimalRefResult,
    AuditedResult,
    BranchCodeResult,
    DaysOverdueResult,
    NotesResult,
)


class ScreeningProtocol(AuditedResult, ActiveResult):
    id: int
    code: str
    name: str
    species: str
    life_stage: str
    interval_days: int


class ProtocolItem(AuditedResult):
    id: int
    protocol_id: int
    kind: str
    label: str
    required: bool


class ProtocolDetail(TypedDict):
    protocol: ScreeningProtocol
    items: list[ProtocolItem]


class WellnessEnrolment(BranchCodeResult, AuditedResult, AnimalRefResult):
    id: int
    species: str
    protocol_id: int
    protocol_code: str
    enrolled_on: str
    next_due_on: str
    status: str
    enrolled_by: int
    enrolled_by_name: str


class OverdueEnrolment(WellnessEnrolment, DaysOverdueResult):
    """An active enrolment whose next check has arrived or passed."""


class WellnessCheck(AuditedResult, NotesResult, AnimalRefResult):
    id: int
    enrolment_id: int
    protocol_code: str
    checked_on: str
    checked_by: int
    checked_by_name: str
    overall_status: str
    next_due_on: str


class WellnessCheckItem(TypedDict):
    id: int
    check_id: int
    protocol_item_id: int
    kind: str
    label: str
    required: bool
    status: str
    finding: str | None


class WellnessCheckDetail(TypedDict):
    check: WellnessCheck
    items: list[WellnessCheckItem]


class ParasiteTreatment(AuditedResult, AnimalRefResult):
    id: int
    product: str
    kind: str
    administered_on: str
    next_due_on: str
    administered_by: int
    administered_by_name: str
    batch: str | None


class ParasiteDue(ParasiteTreatment, DaysOverdueResult):
    """The latest treatment of one kind whose cover has run out."""


class ComplianceRow(BranchCodeResult):
    species: str
    enrolments: int
    up_to_date: int
    overdue: int
    compliance_percent: float


protocol_from_row = row_converter(ScreeningProtocol, "active")
item_from_row = row_converter(ProtocolItem, "required")
enrolment_from_row = row_converter(WellnessEnrolment)
check_from_row = row_converter(WellnessCheck)
check_item_from_row = row_converter(WellnessCheckItem, "required")
treatment_from_row = row_converter(ParasiteTreatment)
compliance_from_row = row_converter(ComplianceRow)
