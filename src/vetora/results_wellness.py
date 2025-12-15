"""Typed preventive-wellness result shapes; see ``vetora.results``.

Keys mirror the protocol, item, enrolment, check and treatment
SELECT lists plus the derived shapes presented beside them: an
overdue enrolment's and a due treatment's ``days_overdue``, the
protocol and check details with their checklist rows, and one
branch/species line of the compliance report. Converters are built
by ``row_converter`` with the 0/1 columns named as booleans.
"""

from __future__ import annotations

from typing import TypedDict

from vetora.common import row_converter
from vetora.results import BranchCodeResult


class ScreeningProtocol(TypedDict):
    id: int
    code: str
    name: str
    species: str
    life_stage: str
    interval_days: int
    active: bool
    created_by: str
    created_at: str


class ProtocolItem(TypedDict):
    id: int
    protocol_id: int
    kind: str
    label: str
    required: bool
    created_by: str
    created_at: str


class ProtocolDetail(TypedDict):
    protocol: ScreeningProtocol
    items: list[ProtocolItem]


class WellnessEnrolment(BranchCodeResult):
    id: int
    animal_id: int
    animal_name: str
    species: str
    protocol_id: int
    protocol_code: str
    enrolled_on: str
    next_due_on: str
    status: str
    enrolled_by: int
    enrolled_by_name: str
    created_by: str
    created_at: str


class OverdueEnrolment(WellnessEnrolment):
    """An active enrolment whose next check has arrived or passed."""

    days_overdue: int


class WellnessCheck(TypedDict):
    id: int
    enrolment_id: int
    animal_id: int
    animal_name: str
    protocol_code: str
    checked_on: str
    checked_by: int
    checked_by_name: str
    overall_status: str
    notes: str | None
    next_due_on: str
    created_by: str
    created_at: str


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


class ParasiteTreatment(TypedDict):
    id: int
    animal_id: int
    animal_name: str
    product: str
    kind: str
    administered_on: str
    next_due_on: str
    administered_by: int
    administered_by_name: str
    batch: str | None
    created_by: str
    created_at: str


class ParasiteDue(ParasiteTreatment):
    """The latest treatment of one kind whose cover has run out."""

    days_overdue: int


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
