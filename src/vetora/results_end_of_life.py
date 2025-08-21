"""Typed end-of-life result shapes; see ``vetora.results``.

Keys mirror the euthanasia, body-care and condolence SELECT lists
plus the derived shapes presented beside them: a body-care fee's
formatted ``fee`` twin (null when no fee was quoted), an overdue
arrangement's or due condolence's ``days_overdue``, and the
per-branch and per-provider summary counts with their formatted fee
totals. Converters present 0/1 flags as booleans and derive the
money twins; summary converters derive theirs.
"""

from __future__ import annotations

import sqlite3
from typing import TypedDict, cast

from vetora.common import bool_fields, row_converter
from vetora.money import format_cents


class EuthanasiaRecord(TypedDict):
    id: int
    animal_id: int
    animal_name: str
    species: str
    owner_id: int
    owner_name: str
    owner_email: str
    branch_id: int
    branch_code: str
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
    created_by: str
    created_at: str


class CondolenceDue(EuthanasiaRecord):
    """A death still owed a condolence past its deadline."""

    condolence_due_on: str
    days_overdue: int


class BodyCareArrangement(TypedDict):
    id: int
    euthanasia_record_id: int
    animal_id: int
    animal_name: str
    owner_id: int
    owner_name: str
    branch_id: int
    branch_code: str
    performed_at: str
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
    created_by: str
    created_at: str


class OverdueBodyCare(BodyCareArrangement):
    """An arrangement waiting too long on its next step."""

    days_overdue: int


class Condolence(TypedDict):
    id: int
    euthanasia_record_id: int
    animal_id: int
    animal_name: str
    owner_id: int
    owner_name: str
    owner_email: str
    channel: str
    template_ref: str | None
    sent_at: str
    sent_by: int
    sent_by_name: str
    notes: str | None
    created_by: str
    created_at: str


class BranchEndOfLifeSummary(TypedDict):
    branch_id: int
    branch_code: str
    branch_name: str
    deaths: int
    individual_cremations: int
    communal_cremations: int
    burials: int
    client_collections: int
    donations: int
    arrangements_open: int
    ashes_awaiting_return: int
    condolences_sent: int
    deaths_without_condolence: int
    body_care_fees_cents: int
    body_care_fees: str


class ProviderSummary(TypedDict):
    provider_name: str | None
    arrangements: int
    arranged: int
    collected_by_provider: int
    cremated: int
    ashes_returned: int
    completed: int
    individual_cremations: int
    communal_cremations: int
    fees_cents: int
    fees: str


euthanasia_from_row = row_converter(EuthanasiaRecord, "owner_present")
condolence_from_row = row_converter(Condolence)


def body_care_from_row(row: sqlite3.Row) -> BodyCareArrangement:
    result = bool_fields(row, "paw_print_requested", "keepsake_requested")
    fee = result["fee_cents"]
    result["fee"] = format_cents(int(fee)) if fee is not None else None
    return cast(BodyCareArrangement, result)


def _fees_from_row(row: sqlite3.Row, cents_key: str, twin_key: str) -> dict[str, object]:
    result = dict(row)
    result[twin_key] = format_cents(int(result[cents_key]))
    return result


def branch_summary_from_row(row: sqlite3.Row) -> BranchEndOfLifeSummary:
    return cast(
        BranchEndOfLifeSummary, _fees_from_row(row, "body_care_fees_cents", "body_care_fees")
    )


def provider_summary_from_row(row: sqlite3.Row) -> ProviderSummary:
    return cast(ProviderSummary, _fees_from_row(row, "fees_cents", "fees"))
