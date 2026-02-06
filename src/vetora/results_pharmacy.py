"""Typed pharmacy result shapes; see ``vetora.results``.

Keys mirror the prescription, dispensing and refill SELECT lists plus
the derived judgements presented beside them: a prescription's
authorised total, what has been dispensed against it, what remains,
how many repeats that leaves and its effective status (``expired``
derived from the expiry date, never stored); a refill-due row's due
date, the basis it was judged on and the chronic-adherence gap flag
when the prescription is linked to a medication schedule. Converters
present 0/1 flags as booleans.
"""

from __future__ import annotations

from typing import TypedDict

from vetora.common import row_converter
from vetora.results import (
    AnimalRefResult,
    AuditedResult,
    BranchResult,
    DaysOverdueResult,
    NotesResult,
    OwnerRefResult,
)

# Below this taken share of logged days over the last 30 days, a
# chronic schedule linked to a prescription flags an adherence gap on
# the refill-due list: the refill conversation is also the adherence
# conversation.
ADHERENCE_GAP_PERCENT = 80.0


class Prescription(AnimalRefResult, OwnerRefResult, BranchResult, AuditedResult, NotesResult):
    id: int
    species: str
    medicine_id: int
    sku: str
    medicine_name: str
    unit: str
    controlled: bool
    prescriber_id: int
    prescriber_name: str
    schedule_id: int | None
    dose_instructions: str
    quantity_per_day: int | None
    quantity_prescribed: int
    repeats_authorised: int
    total_authorised: int
    quantity_dispensed: int
    quantity_remaining: int
    repeats_remaining: int
    dispensing_events: int
    last_dispensed_at: str | None
    issued_at: str
    expires_on: str
    status: str
    effective_status: str
    status_at: str | None
    status_reason: str | None
    warnings: str | None


class DispensingBatchLine(TypedDict):
    id: int
    event_id: int
    batch_id: int
    movement_id: int
    lot: str
    expires_on: str
    quantity: int


class DispensingEvent(AuditedResult, NotesResult):
    id: int
    prescription_id: int
    animal_id: int
    animal_name: str
    branch_id: int
    branch_code: str
    sku: str
    medicine_name: str
    unit: str
    controlled: bool
    dispensed_by: int
    dispensed_by_name: str
    dispensed_at: str
    quantity: int
    label_printed: bool
    witness: str | None
    batches: list[DispensingBatchLine]


class DispensingResult(TypedDict):
    prescription: Prescription
    event: DispensingEvent
    label: str


class PrescriptionDetail(TypedDict):
    prescription: Prescription
    dispensing_events: list[DispensingEvent]
    refill_requests: list[RefillRequest]


class RefillRequest(AuditedResult, NotesResult):
    id: int
    prescription_id: int
    animal_id: int
    animal_name: str
    sku: str
    requested_by: str
    channel: str
    requested_at: str
    quantity_requested: int | None
    status: str
    decided_by: int | None
    decided_by_name: str | None
    decided_at: str | None
    decision_reason: str | None
    dispensing_event_id: int | None


class RefillDue(Prescription, DaysOverdueResult):
    refill_due_on: str
    due_basis: str
    adherence_percent: float | None
    adherence_gap: bool


class PharmacyLabel(TypedDict):
    dispensing_event_id: int
    prescription_id: int
    label_printed: bool
    label: str


class PharmacyBranchSummary(BranchResult):
    prescriptions: int
    active_prescriptions: int
    dispensing_events: int
    quantity_dispensed: int
    controlled_events: int
    labels_not_printed: int
    pending_refill_requests: int


class PharmacyMedicineSummary(TypedDict):
    medicine_id: int
    sku: str
    medicine_name: str
    unit: str
    controlled: bool
    prescriptions: int
    dispensing_events: int
    quantity_dispensed: int
    animals: int


class PharmacyPrescriberSummary(TypedDict):
    prescriber_id: int
    prescriber_name: str
    branch_code: str
    prescriptions: int
    active_prescriptions: int
    quantity_authorised: int
    quantity_dispensed: int
    controlled_prescriptions: int


prescription_from_row = row_converter(Prescription, "controlled")
dispensing_event_from_row = row_converter(DispensingEvent, "controlled", "label_printed")
batch_line_from_row = row_converter(DispensingBatchLine)
refill_request_from_row = row_converter(RefillRequest)
refill_due_from_row = row_converter(RefillDue, "controlled", "adherence_gap")
branch_summary_from_row = row_converter(PharmacyBranchSummary)
medicine_summary_from_row = row_converter(PharmacyMedicineSummary, "controlled")
prescriber_summary_from_row = row_converter(PharmacyPrescriberSummary)
