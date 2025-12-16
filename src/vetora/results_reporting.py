"""Typed operational-reporting result shapes; see ``vetora.results``.

Keys mirror the reporting SELECT lists plus the composites presented
beside them: revenue by method/day with formatted amount twins,
outstanding balances, utilisation by veterinarian/room/kennel,
clinical counts, the vaccination due split, the one-screen
operations summary (surgery day counts and quality counts folded
in), the daily appointment summary, kennel occupancy, surgery
theatre/procedure reporting, and the communication summary/stale
queue. Converters derive the money twins; the rest are plain row
shapes.
"""

from __future__ import annotations

import sqlite3
from typing import TypedDict, cast

from vetora.common import row_converter
from vetora.money import add_formatted_cents
from vetora.results import (
    AuditedResult,
    BranchCodeResult,
    DatedResult,
    PeriodResult,
    VaccinationDue,
)


class _PaymentsRow(TypedDict):
    payments: int
    amount_cents: int
    amount: str


class RevenueByMethod(_PaymentsRow):
    method: str


class RevenueByDay(_PaymentsRow):
    day: str


class RevenueReport(PeriodResult):
    total_cents: int
    total: str
    refunded_cents: int
    refunded: str
    net_cents: int
    net: str
    by_method: list[RevenueByMethod]
    by_day: list[RevenueByDay]


class OutstandingBalance(TypedDict):
    owner_id: int
    owner_name: str
    owner_email: str
    open_invoices: int
    balance_cents: int
    balance: str


class _BookedRow(BranchCodeResult):
    appointments: int
    booked_minutes: int


class DailyVetRow(TypedDict):
    veterinarian_id: int
    veterinarian_name: str
    appointments: int
    booked_minutes: int


class VetUtilisation(DailyVetRow, BranchCodeResult):
    completed: int
    no_shows: int
    cancelled: int


class RoomUtilisation(_BookedRow):
    room_id: int
    room_name: str
    kind: str


class _KennelRow(BranchCodeResult):
    kennel_id: int
    kennel_name: str
    capacity: int


class KennelUtilisation(_KennelRow):
    stays: int
    animal_nights: int


class UtilisationReport(PeriodResult):
    days: int
    by_veterinarian: list[VetUtilisation]
    by_room: list[RoomUtilisation]
    by_kennel: list[KennelUtilisation]


class DiagnosisCount(TypedDict):
    code: str
    total: int


class TreatmentCount(TypedDict):
    kind: str
    status: str
    total: int
    quantity: int


class ClinicalReport(PeriodResult):
    visits_by_status: dict[str, int]
    top_diagnoses: list[DiagnosisCount]
    treatments: list[TreatmentCount]


class VaccinationReport(TypedDict):
    on: str
    within_days: int
    overdue: list[VaccinationDue]
    due_soon: list[VaccinationDue]
    overdue_count: int
    due_soon_count: int


class SurgeryDayCounts(TypedDict):
    surgery_cases_by_status: dict[str, int]
    surgery_cases_in_care: int


class OperationsSummary(SurgeryDayCounts, DatedResult):
    appointments_by_status: dict[str, int]
    animals_boarding: int
    revenue_cents: int
    revenue: str
    owners_with_balances: int
    outstanding_cents: int
    outstanding: str
    medicines_at_or_below_reorder: int
    insurance_open_claims: int
    insurance_approved_outstanding_cents: int
    insurance_approved_outstanding: str
    policies_expiring_within_30_days: int
    controlled_open_investigations: int
    controlled_signoffs_last_30_days: int
    quality_error_count: int
    quality_warning_count: int
    quality_info_count: int


class DailySummary(DatedResult):
    by_status: dict[str, int]
    by_veterinarian: list[DailyVetRow]


class KennelOccupancy(_KennelRow):
    animals_present: int


class TheatreUtilisation(BranchCodeResult):
    theatre_room_id: int
    theatre_name: str
    cases: int
    booked_minutes: int
    utilisation_bps: int


class ProcedureOutcome(TypedDict):
    procedure_code: str
    procedure_name: str
    cases: int
    discharged: int
    cancelled: int
    postponed: int


class SurgeryReport(PeriodResult):
    days: int
    by_theatre: list[TheatreUtilisation]
    by_procedure: list[ProcedureOutcome]
    by_status: dict[str, int]
    by_outcome: dict[str, int]
    complications: int
    drugs_administered: int
    vitals_observations: int


class CommunicationSummary(TypedDict):
    owner_id: int | None
    total: int
    by_status: dict[str, int]
    by_purpose: dict[str, dict[str, int]]


class Communication(AuditedResult):
    id: int
    owner_id: int
    owner_name: str
    animal_id: int | None
    animal_name: str | None
    channel: str
    direction: str
    purpose: str
    subject: str | None
    body: str
    status: str
    related_entity: str | None
    related_id: int | None
    scheduled_after: str | None
    sent_at: str | None
    delivered_at: str | None
    failure_reason: str | None


class StaleCommunications(TypedDict):
    as_of: str
    older_than_hours: int
    stale: int
    communications: list[Communication]


def _amount_from_row(row: sqlite3.Row) -> dict[str, object]:
    return add_formatted_cents(dict(row), "amount_cents")


def revenue_by_method_from_row(row: sqlite3.Row) -> RevenueByMethod:
    return cast(RevenueByMethod, _amount_from_row(row))


def revenue_by_day_from_row(row: sqlite3.Row) -> RevenueByDay:
    return cast(RevenueByDay, _amount_from_row(row))


def outstanding_balance_from_row(row: sqlite3.Row) -> OutstandingBalance:
    return cast(OutstandingBalance, add_formatted_cents(dict(row), "balance_cents"))


vet_utilisation_from_row = row_converter(VetUtilisation)
room_utilisation_from_row = row_converter(RoomUtilisation)
kennel_utilisation_from_row = row_converter(KennelUtilisation)
diagnosis_count_from_row = row_converter(DiagnosisCount)
treatment_count_from_row = row_converter(TreatmentCount)
daily_vet_from_row = row_converter(DailyVetRow)
kennel_occupancy_from_row = row_converter(KennelOccupancy)
theatre_utilisation_from_row = row_converter(TheatreUtilisation)
procedure_outcome_from_row = row_converter(ProcedureOutcome)
communication_from_row = row_converter(Communication)
