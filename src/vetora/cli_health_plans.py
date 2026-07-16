"""CLI surface for pet health plans; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_branches import add_branch_option
from vetora.cli_dispatch import (
    Spec,
    add_animal_argument,
    add_as_of_argument,
    add_date_argument,
    add_group,
    add_limit_argument,
    add_period_arguments,
    add_status_argument,
    table_handler,
)
from vetora.health_plan_enrolments import (
    ENROLMENT_STATUSES,
    cancel_plan_enrolment,
    change_plan_enrolment_status,
    enrol_in_health_plan,
    get_plan_enrolment,
    list_plan_enrolments,
)
from vetora.health_plan_entitlements import (
    entitlement_balance,
    list_entitlement_usage,
    record_entitlement_usage,
)
from vetora.health_plan_payments import (
    PAYMENT_STATUSES,
    get_plan_payment,
    list_plan_payments,
    plan_arrears,
    record_plan_payment,
)
from vetora.health_plan_reporting import (
    branch_plan_summary,
    health_plan_summary,
    plan_revenue,
    renewal_due,
)
from vetora.health_plans import (
    ENTITLEMENT_TYPES,
    create_health_plan,
    get_health_plan,
    list_health_plans,
    set_health_plan_active,
)


def _enrolment_id(parser: argparse.ArgumentParser, *, required: bool = False) -> None:
    parser.add_argument("--enrolment-id", type=int, required=required)


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    plan = add_group(commands, "health-plan", "subscription wellness plans")
    add = plan.add_parser("add", help="put a health plan on sale")
    add.add_argument("--code", required=True, help="short unique code, e.g. WELL12")
    add.add_argument("--name", required=True)
    add.add_argument("--monthly-price", required=True, help="decimal amount, e.g. 25.00")
    add.add_argument("--term-months", type=int, required=True)
    add.add_argument("--vaccinations", type=int, default=0, help="included per term year")
    add.add_argument("--health-checks", type=int, default=0, help="included per term year")
    add.add_argument("--parasite-treatments", type=int, default=0, help="included per term year")
    add.add_argument("--dental-discount-percent", type=int, default=0)
    add.add_argument("--branch", help="branch code (omit to sell network-wide)")
    listing = plan.add_parser("list", help="list health plans")
    add_branch_option(listing, only=True)
    listing.add_argument("--active-only", action="store_true")
    add_limit_argument(listing)
    show = plan.add_parser("show", help="show one health plan")
    show.add_argument("plan_id", type=int)
    for verb, help_text in (
        ("deactivate", "retire a plan from sale"),
        ("activate", "return a retired plan to sale"),
    ):
        step = plan.add_parser(verb, help=help_text)
        step.add_argument("plan_id", type=int)
    summary = plan.add_parser("summary", help="enrolments and money per plan")
    add_as_of_argument(summary)
    add_branch_option(summary, only=True)

    enrolment = add_group(commands, "plan-enrolment", "animals subscribed to health plans")
    enrol = enrolment.add_parser("add", help="enrol an animal and generate its schedule")
    add_animal_argument(enrol, required=True)
    enrol.add_argument("--plan-id", type=int, required=True)
    add_date_argument(enrol, "--started-on")
    add_branch_option(enrol)
    enrol.add_argument("--payment-method-note", help="e.g. card on file, direct debit")
    enrolments = enrolment.add_parser("list", help="list enrolments, soonest term end first")
    add_animal_argument(enrolments)
    enrolments.add_argument("--plan-id", type=int)
    add_status_argument(enrolments, ENROLMENT_STATUSES)
    add_branch_option(enrolments, only=True)
    add_limit_argument(enrolments)
    show_enrolment = enrolment.add_parser("show", help="show one enrolment")
    show_enrolment.add_argument("enrolment_id", type=int)
    for verb, help_text in (
        ("pause", "pause an enrolment (entitlement use freezes)"),
        ("resume", "resume a paused enrolment"),
    ):
        step = enrolment.add_parser(verb, help=help_text)
        step.add_argument("enrolment_id", type=int)
    cancel = enrolment.add_parser("cancel", help="cancel with an agreed settlement")
    cancel.add_argument("enrolment_id", type=int)
    cancel.add_argument("--reason", required=True)
    cancel.add_argument("--settlement-note", required=True)
    add_date_argument(cancel, "--cancelled-on")
    entitlements = enrolment.add_parser(
        "entitlements", help="included, used and remaining for the term year"
    )
    entitlements.add_argument("enrolment_id", type=int)
    add_as_of_argument(entitlements)
    use = enrolment.add_parser("use", help="consume one included entitlement")
    use.add_argument("enrolment_id", type=int)
    use.add_argument("--type", dest="entitlement_type", choices=ENTITLEMENT_TYPES, required=True)
    add_date_argument(use, "--used-on")
    use.add_argument("--linked-record-reference", help="e.g. vaccination:12")
    use.add_argument("--value", default="0", help="list value consumed, e.g. 40.00")
    usage = enrolment.add_parser("usage", help="list entitlement usage, newest first")
    _enrolment_id(usage)
    usage.add_argument("--type", dest="entitlement_type", choices=ENTITLEMENT_TYPES)
    add_limit_argument(usage)
    arrears = enrolment.add_parser("arrears", help="unpaid instalments past due")
    add_as_of_argument(arrears)
    add_branch_option(arrears, only=True)
    add_limit_argument(arrears)
    renewal = enrolment.add_parser("renewal-due", help="terms ending inside a window")
    renewal.add_argument("--within-days", type=int, default=30)
    add_as_of_argument(renewal)
    add_branch_option(renewal, only=True)
    add_limit_argument(renewal)
    branch_summary = enrolment.add_parser("branch-summary", help="enrolments and money per branch")
    add_as_of_argument(branch_summary)
    revenue = enrolment.add_parser("revenue", help="due versus collected per branch")
    add_period_arguments(revenue, required=True)
    add_branch_option(revenue, only=True)

    payment = add_group(commands, "plan-payment", "health plan instalments")
    payments = payment.add_parser("list", help="list instalments, soonest due first")
    _enrolment_id(payments)
    add_status_argument(payments, PAYMENT_STATUSES)
    add_branch_option(payments, only=True)
    add_limit_argument(payments)
    show_payment = payment.add_parser("show", help="show one instalment")
    show_payment.add_argument("payment_id", type=int)
    pay = payment.add_parser("pay", help="record an instalment paid in full")
    pay.add_argument("payment_id", type=int)
    add_date_argument(pay, "--paid-on")
    pay.add_argument("--method", dest="payment_method", default="card")
    pay.add_argument("--reference")


_SPECS: dict[tuple[str, str], Spec] = {
    ("health-plan", "add"): (
        create_health_plan,
        (
            "code",
            "name",
            "monthly_price",
            "term_months",
            "vaccinations",
            "health_checks",
            "parasite_treatments",
            "dental_discount_percent",
            "branch",
        ),
        True,
    ),
    ("health-plan", "list"): (list_health_plans, ("branch", "active_only", "limit"), False),
    ("health-plan", "show"): (get_health_plan, ("plan_id",), False),
    ("health-plan", "deactivate"): (
        set_health_plan_active,
        ("plan_id",),
        True,
        {"active": False},
    ),
    ("health-plan", "activate"): (set_health_plan_active, ("plan_id",), True, {"active": True}),
    ("health-plan", "summary"): (health_plan_summary, ("as_of", "branch"), False),
    ("plan-enrolment", "add"): (
        enrol_in_health_plan,
        ("animal_id", "plan_id", "started_on", "branch", "payment_method_note"),
        True,
    ),
    ("plan-enrolment", "list"): (
        list_plan_enrolments,
        ("animal_id", "plan_id", "status", "branch", "limit"),
        False,
    ),
    ("plan-enrolment", "show"): (get_plan_enrolment, ("enrolment_id",), False),
    ("plan-enrolment", "pause"): (
        change_plan_enrolment_status,
        ("enrolment_id",),
        True,
        {"new_status": "paused"},
    ),
    ("plan-enrolment", "resume"): (
        change_plan_enrolment_status,
        ("enrolment_id",),
        True,
        {"new_status": "active"},
    ),
    ("plan-enrolment", "cancel"): (
        cancel_plan_enrolment,
        ("enrolment_id", "reason", "settlement_note", "cancelled_on"),
        True,
    ),
    ("plan-enrolment", "entitlements"): (
        entitlement_balance,
        ("enrolment_id", "as_of"),
        False,
    ),
    ("plan-enrolment", "use"): (
        record_entitlement_usage,
        ("enrolment_id", "entitlement_type", "used_on", "linked_record_reference", "value"),
        True,
    ),
    ("plan-enrolment", "usage"): (
        list_entitlement_usage,
        ("enrolment_id", "entitlement_type", "limit"),
        False,
    ),
    ("plan-enrolment", "arrears"): (plan_arrears, ("as_of", "branch", "limit"), False),
    ("plan-enrolment", "renewal-due"): (
        renewal_due,
        ("within_days", "as_of", "branch", "limit"),
        False,
    ),
    ("plan-enrolment", "branch-summary"): (branch_plan_summary, ("as_of",), False),
    ("plan-enrolment", "revenue"): (plan_revenue, ("from_date", "to_date", "branch"), False),
    ("plan-payment", "list"): (
        list_plan_payments,
        ("enrolment_id", "status", "branch", "limit"),
        False,
    ),
    ("plan-payment", "show"): (get_plan_payment, ("payment_id",), False),
    ("plan-payment", "pay"): (
        record_plan_payment,
        ("payment_id", "paid_on", "payment_method", "reference"),
        True,
    ),
}

_RENAMES = {
    ("health-plan", "add"): {
        "vaccinations": "vaccinations_included",
        "health_checks": "health_checks_included",
        "parasite_treatments": "parasite_treatments_included",
    }
}

handle = table_handler(_SPECS, _RENAMES)
