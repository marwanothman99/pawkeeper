"""Typed credit-control and debt-management result shapes.

Keys mirror the SELECT lists in ``credit_control``, ``debt_chases``
and ``payment_plans`` plus the derived figures presented beside
them: an account's available credit and over-limit flag against
the debt derived from invoice balances, the formatted money twins
beside every ``*_cents`` figure, and an instalment's remaining
balance. The converters are the one place those derivations
happen, so the CLI and reports never restate the arithmetic.
"""

from __future__ import annotations

import sqlite3
from typing import TypedDict, cast

from pawkeeper.common import row_converter
from pawkeeper.money import add_formatted_cents, format_cents
from pawkeeper.results import AuditedResult, OwnerRefResult

BUCKET_KEYS = (
    "current_cents",
    "bucket_1_30_cents",
    "bucket_31_60_cents",
    "bucket_61_90_cents",
    "bucket_90_plus_cents",
    "total_cents",
)


class BucketResult(TypedDict):
    """Aged-debt buckets, in cents with formatted twins."""

    current_cents: int
    current: str
    bucket_1_30_cents: int
    bucket_1_30: str
    bucket_31_60_cents: int
    bucket_31_60: str
    bucket_61_90_cents: int
    bucket_61_90: str
    bucket_90_plus_cents: int
    bucket_90_plus: str
    total_cents: int
    total: str
    invoice_count: int
    as_of: str


class CreditAccount(AuditedResult, OwnerRefResult):
    id: int
    credit_limit_cents: int
    credit_limit: str
    terms_days: int
    status: str
    hold_reason: str | None
    status_changed_at: str
    debt_cents: int
    debt: str
    available_cents: int
    available: str
    over_limit: bool


class AgedDebt(BucketResult, OwnerRefResult):
    terms_days: int


class BranchDebt(BucketResult):
    branch_id: int
    branch_code: str
    branch_name: str
    client_count: int


class DebtChase(AuditedResult, OwnerRefResult):
    id: int
    chased_at: str
    channel: str
    stage: str
    outcome: str
    next_action_on: str | None
    override_reason: str | None


class PaymentPlan(AuditedResult, OwnerRefResult):
    id: int
    total_cents: int
    total: str
    instalments_count: int
    frequency: str
    started_on: str
    status: str
    cancel_reason: str | None
    paid_cents: int
    paid: str
    remaining_cents: int
    remaining: str
    instalments_paid: int
    overdue_instalments: int
    max_days_overdue: int
    next_due_on: str | None


class PaymentPlanInstalment(TypedDict):
    id: int
    plan_id: int
    sequence: int
    due_on: str
    amount_cents: int
    amount: str
    paid_on: str | None
    paid_amount_cents: int | None
    paid_amount: str | None
    remaining_cents: int
    remaining: str
    state: str
    days_overdue: int


def credit_account_from_row(row: sqlite3.Row) -> CreditAccount:
    account = dict(row)
    account["available_cents"] = int(account["credit_limit_cents"]) - int(account["debt_cents"])
    account["over_limit"] = int(account["debt_cents"]) > int(account["credit_limit_cents"])
    return cast(
        CreditAccount,
        add_formatted_cents(account, "credit_limit_cents", "debt_cents", "available_cents"),
    )


def aged_debt_from_row(row: sqlite3.Row) -> AgedDebt:
    return cast(AgedDebt, add_formatted_cents(dict(row), *BUCKET_KEYS))


def branch_debt_from_row(row: sqlite3.Row) -> BranchDebt:
    return cast(BranchDebt, add_formatted_cents(dict(row), *BUCKET_KEYS))


def payment_plan_from_row(row: sqlite3.Row) -> PaymentPlan:
    return cast(
        PaymentPlan,
        add_formatted_cents(dict(row), "total_cents", "paid_cents", "remaining_cents"),
    )


def instalment_from_row(row: sqlite3.Row) -> PaymentPlanInstalment:
    instalment = dict(row)
    paid = instalment["paid_amount_cents"]
    instalment["remaining_cents"] = int(instalment["amount_cents"]) - int(paid or 0)
    instalment["paid_amount"] = format_cents(int(paid)) if paid is not None else None
    return cast(
        PaymentPlanInstalment,
        add_formatted_cents(instalment, "amount_cents", "remaining_cents"),
    )


chase_from_row = row_converter(DebtChase)
