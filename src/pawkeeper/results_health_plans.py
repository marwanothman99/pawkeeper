"""Typed pet health plan shapes; see ``pawkeeper.results``.

Money rides as integer cents plus the formatted twin beside it,
derived in the converters below. An enrolment's ``status`` is the
presented status - ``completed`` derived from ``ends_on`` once the
term has passed - with ``stored_status`` beside it so the sweep
that catches storage up at re-enrolment stays visible rather than
silent. A payment's ``status`` is likewise derived from ``due_on``
and ``paid_on`` at read time.
"""

from __future__ import annotations

import sqlite3
from typing import TypedDict, cast

from pawkeeper.common import row_converter
from pawkeeper.money import add_formatted_cents
from pawkeeper.results import (
    ActiveResult,
    AnimalRefResult,
    AuditedResult,
    BranchResult,
    CreatedResult,
    DaysOverdueResult,
    OwnerRefResult,
    PeriodResult,
)


class HealthPlan(AuditedResult, ActiveResult):
    id: int
    branch_id: int | None
    branch_code: str | None
    code: str
    name: str
    monthly_price_cents: int
    monthly_price: str
    term_months: int
    vaccinations_included: int
    health_checks_included: int
    parasite_treatments_included: int
    dental_discount_percent: int


class PlanEnrolment(AuditedResult, BranchResult, AnimalRefResult, OwnerRefResult):
    id: int
    plan_id: int
    plan_code: str
    plan_name: str
    started_on: str
    ends_on: str
    monthly_price_cents: int
    monthly_price: str
    status: str
    stored_status: str
    payment_method_note: str | None
    cancel_reason: str | None
    settlement_note: str | None
    cancelled_on: str | None
    payments_total_cents: int
    payments_total: str
    paid_to_date_cents: int
    paid_to_date: str
    outstanding_cents: int
    outstanding: str
    value_used_cents: int
    value_used: str
    settlement_variance_cents: int
    settlement_variance: str


class RenewalDueEnrolment(PlanEnrolment):
    """An open enrolment whose term ends inside the window."""

    days_until_end: int


class PlanPayment(CreatedResult, BranchResult, AnimalRefResult, OwnerRefResult):
    id: int
    enrolment_id: int
    plan_code: str
    sequence: int
    due_on: str
    amount_cents: int
    amount: str
    paid_on: str | None
    payment_method: str | None
    reference: str | None
    recorded_by: str | None
    status: str


class ArrearsPayment(PlanPayment, DaysOverdueResult):
    """An unpaid instalment past its due date."""


class EntitlementUsage(AuditedResult, BranchResult, AnimalRefResult):
    id: int
    enrolment_id: int
    plan_code: str
    entitlement_type: str
    used_on: str
    linked_record_reference: str | None
    value_cents: int
    value: str


class EntitlementBalance(TypedDict):
    enrolment_id: int
    entitlement_type: str
    included: int
    used: int
    remaining: int
    window_start_on: str
    window_end_on: str


class _PlanSummaryCounts(TypedDict):
    enrolments: int
    active_enrolments: int
    paused_enrolments: int
    cancelled_enrolments: int
    completed_enrolments: int
    animals: int
    due_cents: int
    due: str
    collected_cents: int
    collected: str
    arrears_cents: int
    arrears: str
    arrears_payments: int
    usage_records: int


class HealthPlanSummary(_PlanSummaryCounts, ActiveResult):
    plan_id: int
    plan_code: str
    plan_name: str
    branch_id: int | None
    branch_code: str | None


class BranchPlanSummary(_PlanSummaryCounts, BranchResult):
    pass


class PlanRevenueRow(PeriodResult, BranchResult):
    enrolments_started: int
    payments_due: int
    due_cents: int
    due: str
    payments_collected: int
    collected_cents: int
    collected: str


def _money(row: sqlite3.Row, *keys: str) -> dict[str, object]:
    return cast(dict[str, object], add_formatted_cents(dict(row), *keys))


def health_plan_from_row(row: sqlite3.Row) -> HealthPlan:
    result = _money(row, "monthly_price_cents")
    result["active"] = bool(result["active"])
    return cast(HealthPlan, result)


def plan_enrolment_from_row(row: sqlite3.Row) -> PlanEnrolment:
    result = dict(row)
    result["settlement_variance_cents"] = int(result["paid_to_date_cents"]) - int(
        result["value_used_cents"]
    )
    return cast(
        PlanEnrolment,
        _money(
            cast(sqlite3.Row, result),
            "monthly_price_cents",
            "payments_total_cents",
            "paid_to_date_cents",
            "outstanding_cents",
            "value_used_cents",
            "settlement_variance_cents",
        ),
    )


def renewal_due_from_row(row: sqlite3.Row) -> RenewalDueEnrolment:
    return cast(RenewalDueEnrolment, plan_enrolment_from_row(row))


def plan_payment_from_row(row: sqlite3.Row) -> PlanPayment:
    return cast(PlanPayment, _money(row, "amount_cents"))


def arrears_payment_from_row(row: sqlite3.Row) -> ArrearsPayment:
    return cast(ArrearsPayment, plan_payment_from_row(row))


def entitlement_usage_from_row(row: sqlite3.Row) -> EntitlementUsage:
    return cast(EntitlementUsage, _money(row, "value_cents"))


entitlement_balance_from_row = row_converter(EntitlementBalance)


def _summary_from_row(row: sqlite3.Row) -> dict[str, object]:
    return _money(row, "due_cents", "collected_cents", "arrears_cents")


def health_plan_summary_from_row(row: sqlite3.Row) -> HealthPlanSummary:
    result = _summary_from_row(row)
    result["active"] = bool(result["active"])
    return cast(HealthPlanSummary, result)


def branch_plan_summary_from_row(row: sqlite3.Row) -> BranchPlanSummary:
    return cast(BranchPlanSummary, _summary_from_row(row))


def plan_revenue_from_row(row: sqlite3.Row) -> PlanRevenueRow:
    return cast(PlanRevenueRow, _money(row, "due_cents", "collected_cents"))
