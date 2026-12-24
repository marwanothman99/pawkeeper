"""Typed treatment-estimate result shapes; see ``pawkeeper.results``.

Keys mirror the estimate, line and consent SELECT lists plus the
derived keys presented beside them: the formatted money twins
(``total`` beside ``total_cents``, as billing presents them), the
``effective_status`` that derives ``expired`` from a sent estimate
past its validity, and the deposit due/paid/balance/status the
``estimate_totals`` view derives. The variance shape pairs an
accepted estimate's total with its converted invoice's actuals;
acceptance summaries count decided estimates per branch or creator.
"""

from __future__ import annotations

import sqlite3
from typing import TypedDict, cast

from pawkeeper.common import row_converter
from pawkeeper.money import add_formatted_cents, format_cents
from pawkeeper.results import (
    AnimalRefResult,
    AuditedResult,
    BranchResult,
    NotesResult,
    OwnerRefResult,
)
from pawkeeper.results_finance import MoneyTotalsResult


class _DepositMoney(TypedDict):
    deposit_due_cents: int
    deposit_due: str
    deposit_paid_cents: int
    deposit_paid: str
    deposit_balance_cents: int
    deposit_balance: str


class Estimate(
    AnimalRefResult,
    OwnerRefResult,
    BranchResult,
    AuditedResult,
    NotesResult,
    MoneyTotalsResult,
    _DepositMoney,
):
    id: int
    species: str
    title: str
    status: str
    effective_status: str
    valid_until: str
    line_count: int
    deposit_cents: int | None
    deposit_percent_bps: int | None
    deposit_status: str
    deposit_method: str | None
    deposit_reference: str | None
    deposit_paid_at: str | None
    sent_at: str | None
    decided_at: str | None
    decline_reason: str | None
    superseded_by_id: int | None
    converted_invoice_id: int | None
    converted_at: str | None


class EstimateLine(TypedDict):
    id: int
    estimate_id: int
    price_code: str | None
    medicine_id: int | None
    medicine_sku: str | None
    medicine_name: str | None
    description: str
    quantity: int
    unit_cents: int
    unit_price: str
    line_total_cents: int
    line_total: str
    created_at: str


class EstimateConsent(NotesResult):
    id: int
    estimate_id: int
    accepted_by: str
    channel: str
    recorded_by: str
    recorded_at: str
    consent_text_version: str
    consent_text: str
    consent_hash: str


class EstimateDetail(TypedDict):
    estimate: Estimate
    lines: list[EstimateLine]
    consent: EstimateConsent | None


class EstimateDocument(TypedDict):
    estimate_id: int
    document: str


class EstimateConversion(TypedDict):
    estimate: Estimate
    invoice_id: int


class ExpiringEstimate(Estimate):
    days_remaining: int


class EstimateVariance(Estimate):
    invoice_status: str
    invoiced_subtotal_cents: int
    invoiced_subtotal: str
    invoiced_tax_cents: int
    invoiced_tax: str
    invoiced_total_cents: int
    invoiced_total: str
    invoiced_paid_cents: int
    invoiced_paid: str
    invoiced_balance_cents: int
    invoiced_balance: str
    variance_cents: int
    variance: str
    variance_percent: float | None


class _AcceptanceCounts(TypedDict):
    estimates: int
    draft: int
    sent: int
    accepted: int
    declined: int
    superseded: int
    decided: int
    acceptance_rate_percent: float | None
    estimated_total_cents: int
    estimated_total: str
    accepted_total_cents: int
    accepted_total: str
    deposit_due_cents: int
    deposit_due: str
    deposit_paid_cents: int
    deposit_paid: str


class BranchAcceptance(_AcceptanceCounts, BranchResult):
    pass


class CreatorAcceptance(_AcceptanceCounts):
    created_by: str


class EstimatePipelineRow(_DepositMoney):
    effective_status: str
    estimates: int
    converted: int
    estimated_total_cents: int
    estimated_total: str
    oldest_created_at: str | None
    newest_created_at: str | None


_ESTIMATE_MONEY_KEYS = (
    "discount_cents",
    "subtotal_cents",
    "tax_cents",
    "total_cents",
    "deposit_due_cents",
    "deposit_paid_cents",
    "deposit_balance_cents",
)


def estimate_from_row(row: sqlite3.Row) -> Estimate:
    return cast(Estimate, add_formatted_cents(dict(row), *_ESTIMATE_MONEY_KEYS))


def estimate_line_from_row(row: sqlite3.Row) -> EstimateLine:
    line = dict(row)
    line["unit_price"] = format_cents(int(line["unit_cents"]))
    line["line_total"] = format_cents(int(line["line_total_cents"]))
    return cast(EstimateLine, line)


def expiring_estimate_from_row(row: sqlite3.Row) -> ExpiringEstimate:
    return cast(ExpiringEstimate, estimate_from_row(row))


def variance_from_row(row: sqlite3.Row) -> EstimateVariance:
    result = add_formatted_cents(
        dict(row),
        *_ESTIMATE_MONEY_KEYS,
        "invoiced_subtotal_cents",
        "invoiced_tax_cents",
        "invoiced_total_cents",
        "invoiced_paid_cents",
        "invoiced_balance_cents",
        "variance_cents",
    )
    total = int(result["total_cents"])
    result["variance_percent"] = (
        round(100.0 * int(result["variance_cents"]) / total, 2) if total else None
    )
    return cast(EstimateVariance, result)


def _acceptance_from_row(row: sqlite3.Row) -> dict[str, object]:
    result = add_formatted_cents(
        dict(row),
        "estimated_total_cents",
        "accepted_total_cents",
        "deposit_due_cents",
        "deposit_paid_cents",
    )
    decided = int(result["decided"])
    result["acceptance_rate_percent"] = (
        round(100.0 * int(result["accepted"]) / decided, 2) if decided else None
    )
    return cast(dict[str, object], result)


def branch_acceptance_from_row(row: sqlite3.Row) -> BranchAcceptance:
    return cast(BranchAcceptance, _acceptance_from_row(row))


def creator_acceptance_from_row(row: sqlite3.Row) -> CreatorAcceptance:
    return cast(CreatorAcceptance, _acceptance_from_row(row))


estimate_consent_from_row = row_converter(EstimateConsent)


def pipeline_row_from_row(row: sqlite3.Row) -> EstimatePipelineRow:
    return cast(
        EstimatePipelineRow,
        add_formatted_cents(
            dict(row),
            "estimated_total_cents",
            "deposit_due_cents",
            "deposit_paid_cents",
            "deposit_balance_cents",
        ),
    )
