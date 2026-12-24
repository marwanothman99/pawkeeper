"""Typed surgery result shapes; see ``pawkeeper.results``.

Keys mirror the procedure and case SELECT lists plus the checklist
shape presented beside a case: the effective weight (the checklist
weight when recorded, else the animal's), which checklist items are
still missing, and whether the checklist is complete. The case
converter presents the three 0/1 checklist flags as booleans and
derives that checklist shape; the procedure converter presents its
0/1 ``active`` flag as a boolean.
"""

from __future__ import annotations

import sqlite3
from typing import cast

from pawkeeper.common import bool_fields, row_converter
from pawkeeper.results import (
    ActiveResult,
    AnimalRefResult,
    AuditedResult,
    BranchResult,
    CreatedResult,
    OwnerRefResult,
)


class SurgeryProcedure(CreatedResult, ActiveResult):
    id: int
    code: str
    name: str
    typical_duration_minutes: int
    price_code: str | None


class SurgeryCase(AuditedResult, BranchResult, AnimalRefResult, OwnerRefResult):
    id: int
    animal_weight_grams: int | None
    procedure_id: int
    procedure_code: str
    procedure_name: str
    price_code: str | None
    surgeon_id: int
    surgeon_name: str
    anaesthetist_id: int
    anaesthetist_name: str
    anaesthetist_role: str
    theatre_room_id: int
    theatre_name: str
    starts_at: str
    ends_at: str
    status: str
    fasting_confirmed: bool
    consent_signed: bool
    bloodwork_done: bool
    weight_grams: int | None
    status_reason: str | None
    post_op_instructions: str | None
    outcome: str | None
    follow_up_appointment_id: int | None
    admitted_at: str | None
    anaesthetised_at: str | None
    in_progress_at: str | None
    recovery_at: str | None
    discharged_at: str | None
    effective_weight_grams: int | None
    checklist_missing: list[str]
    checklist_complete: bool


class AnaesthesiaDrug(CreatedResult):
    id: int
    case_id: int
    medicine_id: int
    sku: str
    medicine_name: str
    unit: str
    controlled: bool
    status: str
    dose_mg_per_kg: str
    concentration_mg_per_ml: str | None
    planned_dose_mg: str
    planned_volume_ml: str | None
    administered_dose_mg: str | None
    quantity_units: int
    price_code: str | None
    administered_by: str | None
    administered_at: str | None
    witness: str | None


procedure_from_row = row_converter(SurgeryProcedure, "active")
drug_from_row = row_converter(AnaesthesiaDrug, "controlled")


def case_from_row(row: sqlite3.Row) -> SurgeryCase:
    result = bool_fields(row, "fasting_confirmed", "consent_signed", "bloodwork_done")
    result["effective_weight_grams"] = result["weight_grams"] or result["animal_weight_grams"]
    missing = [
        label
        for label, done in (
            ("fasting", result["fasting_confirmed"]),
            ("consent", result["consent_signed"]),
            ("bloodwork", result["bloodwork_done"]),
            ("weight", result["effective_weight_grams"] is not None),
        )
        if not done
    ]
    result["checklist_missing"] = missing
    result["checklist_complete"] = not missing
    return cast(SurgeryCase, result)
