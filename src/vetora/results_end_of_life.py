"""Typed end-of-life result shapes; see ``vetora.results``.

Keys mirror the death, euthanasia, body-care and condolence SELECT
lists plus the derived shapes presented beside them: a body-care
fee's formatted ``fee`` twin (null when no fee was quoted), an
overdue arrangement's or due condolence's ``days_overdue``, the
per-branch/manner death counts, a deceased animal's still-future
booking, and the per-branch and per-provider summary counts with
their formatted fee totals. Converters present 0/1 flags as
booleans and derive the money twins; summary converters derive
theirs.
"""

from __future__ import annotations

import sqlite3
from typing import TypedDict, cast

from vetora.common import bool_fields, row_converter
from vetora.money import add_formatted_cents, format_cents
from vetora.results import AnimalOwnerBranchResult, AuditedResult


class EuthanasiaRecord(AnimalOwnerBranchResult, AuditedResult):
    attending_staff_id: int
    attending_name: str
    consent_reference: str
    consent_recorded_by: int
    consent_recorded_by_name: str
    consent_at: str
    performed_at: str
    reason_category: str
    reason_notes: str | None
    method_notes: str | None
    witness_staff_id: int | None
    witness_name: str | None
    owner_present: bool


class DeathRecord(AnimalOwnerBranchResult, AuditedResult):
    manner: str
    died_at: str
    recorded_by: int
    recorded_by_name: str
    cause: str | None
    notes: str | None
    euthanasia_record_id: int | None
    admission_id: int | None


class CondolenceDue(DeathRecord):
    """A death still owed a condolence past its deadline."""

    condolence_due_on: str
    days_overdue: int


class DeathSummaryRow(TypedDict):
    branch_id: int
    branch_code: str
    manner: str
    deaths: int


class FutureBooking(TypedDict):
    """An open booking still ahead for a deceased animal."""

    booking_kind: str
    booking_id: int
    animal_id: int
    animal_name: str
    death_record_id: int
    died_at: str
    manner: str
    starts_at: str
    status: str
    branch_id: int | None
    branch_code: str | None


class _AftercareResult(TypedDict):
    """The death, animal and owner an aftercare row hangs off."""

    id: int
    death_record_id: int
    animal_id: int
    animal_name: str
    owner_id: int
    owner_name: str


class BodyCareArrangement(_AftercareResult, AuditedResult):
    branch_id: int
    branch_code: str
    manner: str
    died_at: str
    arrangement_type: str
    provider_name: str | None
    status: str
    arranged_at: str
    collected_at: str | None
    cremated_at: str | None
    ashes_returned_at: str | None
    ashes_return_method: str | None
    ashes_returned_to: str | None
    completed_at: str | None
    paw_print_requested: bool
    keepsake_requested: bool
    keepsake_description: str | None
    fee_cents: int | None
    fee: str | None
    notes: str | None


class OverdueBodyCare(BodyCareArrangement):
    """An arrangement waiting too long on its next step."""

    days_overdue: int


class Condolence(_AftercareResult, AuditedResult):
    owner_email: str
    channel: str
    template_ref: str | None
    sent_at: str
    sent_by: int
    sent_by_name: str
    notes: str | None


class _CremationCounts(TypedDict):
    """The cremation-type counts both summaries present."""

    individual_cremations: int
    communal_cremations: int


class BranchEndOfLifeSummary(_CremationCounts):
    branch_id: int
    branch_code: str
    branch_name: str
    deaths: int
    burials: int
    client_collections: int
    donations: int
    arrangements_open: int
    ashes_awaiting_return: int
    condolences_sent: int
    deaths_without_condolence: int
    body_care_fees_cents: int
    body_care_fees: str


class ProviderSummary(_CremationCounts):
    provider_name: str | None
    arrangements: int
    arranged: int
    collected_by_provider: int
    cremated: int
    ashes_returned: int
    completed: int
    fees_cents: int
    fees: str


euthanasia_from_row = row_converter(EuthanasiaRecord, "owner_present")
death_from_row = row_converter(DeathRecord)
death_summary_from_row = row_converter(DeathSummaryRow)
future_booking_from_row = row_converter(FutureBooking)
condolence_from_row = row_converter(Condolence)


def body_care_from_row(row: sqlite3.Row) -> BodyCareArrangement:
    result = bool_fields(row, "paw_print_requested", "keepsake_requested")
    fee = result["fee_cents"]
    result["fee"] = format_cents(int(fee)) if fee is not None else None
    return cast(BodyCareArrangement, result)


def branch_summary_from_row(row: sqlite3.Row) -> BranchEndOfLifeSummary:
    return cast(BranchEndOfLifeSummary, add_formatted_cents(dict(row), "body_care_fees_cents"))


def provider_summary_from_row(row: sqlite3.Row) -> ProviderSummary:
    return cast(ProviderSummary, add_formatted_cents(dict(row), "fees_cents"))
