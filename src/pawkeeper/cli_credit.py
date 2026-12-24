"""CLI surface for credit control and debt management; parsing only."""

from __future__ import annotations

import argparse
from typing import Any, cast

from pawkeeper.cli_dispatch import (
    Spec,
    add_as_of_argument,
    add_branch_argument,
    add_date_argument,
    add_group,
    add_instant_argument,
    add_limit_argument,
    add_owner_argument,
    add_status_argument,
    spec_table,
    table_handler,
)
from pawkeeper.credit_control import (
    ACCOUNT_STATUSES,
    change_credit_status,
    get_credit_account,
    list_credit_accounts,
    over_limit_accounts,
    set_credit_account,
)
from pawkeeper.debt_chases import (
    CHANNELS,
    STAGES,
    due_debt_chases,
    list_debt_chases,
    record_debt_chase,
)
from pawkeeper.debt_reporting import aged_debt, branch_debt_summary, list_aged_debt
from pawkeeper.payment_plans import (
    FREQUENCIES,
    PLAN_STATUSES,
    cancel_payment_plan,
    create_payment_plan,
    get_payment_plan,
    list_instalments,
    list_payment_plans,
    pay_instalment,
)


def _owner_listing(
    group: argparse._SubParsersAction[Any], help_text: str, *, as_of: bool = False
) -> argparse.ArgumentParser:
    listing = group.add_parser("list", help=help_text)
    add_owner_argument(listing, required=True)
    if as_of:
        add_as_of_argument(listing)
    add_limit_argument(listing)
    return cast(argparse.ArgumentParser, listing)


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    account = add_group(commands, "credit-account", "client credit limits and holds")
    set_account = account.add_parser("set", help="create or revise a credit account (manager)")
    add_owner_argument(set_account, required=True)
    set_account.add_argument("--credit-limit", required=True, help="decimal, e.g. 500.00")
    set_account.add_argument("--terms-days", type=int, default=30)
    show = account.add_parser("show", help="show a client's credit account and debt")
    add_owner_argument(show, required=True)
    listing = account.add_parser("list", help="list credit accounts")
    add_status_argument(listing, ACCOUNT_STATUSES)
    add_limit_argument(listing)
    hold = account.add_parser("hold", help="put an account on hold with a reason (manager)")
    add_owner_argument(hold, required=True)
    hold.add_argument("--reason", required=True)
    for verb, help_text in (
        ("release", "release a held account (manager)"),
        ("close", "close an account with no debt (manager)"),
    ):
        step = account.add_parser(verb, help=help_text)
        add_owner_argument(step, required=True)
    over = account.add_parser("over-limit", help="open accounts owing past their limit")
    add_limit_argument(over)

    debt = add_group(commands, "debt", "aged client debt")
    aged = debt.add_parser("aged", help="one client's debt in ageing buckets")
    add_owner_argument(aged, required=True)
    add_as_of_argument(aged)
    aged_list = debt.add_parser("list", help="every client owing, largest first")
    add_as_of_argument(aged_list)
    add_limit_argument(aged_list)
    branch = debt.add_parser("branch-summary", help="debt ageing per branch, zeroes included")
    add_as_of_argument(branch)
    add_branch_argument(branch, help_text="branch code or id")

    chase = add_group(commands, "debt-chase", "recorded pursuit of client debt")
    record = chase.add_parser("record", help="record a chase at the next stage")
    add_owner_argument(record, required=True)
    record.add_argument("--channel", choices=CHANNELS, required=True)
    record.add_argument("--stage", choices=STAGES, required=True)
    record.add_argument("--outcome", required=True)
    add_instant_argument(record, "--chased-at")
    add_date_argument(record, "--next-action-on")
    record.add_argument("--override-reason", help="manager override for a referral")
    _owner_listing(chase, "list a client's chases")
    due = chase.add_parser("due", help="latest chases whose next action is due")
    add_as_of_argument(due)
    add_limit_argument(due)

    plan = add_group(commands, "payment-plan", "debt spread over instalments")
    create = plan.add_parser("create", help="agree a plan over the client's debt")
    add_owner_argument(create, required=True)
    create.add_argument("--instalments", type=int, required=True)
    create.add_argument("--frequency", choices=FREQUENCIES, required=True)
    add_date_argument(create, "--started-on")
    show_plan = plan.add_parser("show", help="show a payment plan")
    show_plan.add_argument("plan_id", type=int)
    add_as_of_argument(show_plan)
    plan_list = plan.add_parser("list", help="list payment plans")
    add_owner_argument(plan_list)
    add_status_argument(plan_list, PLAN_STATUSES)
    add_as_of_argument(plan_list)
    add_limit_argument(plan_list)
    instalments = plan.add_parser("instalments", help="a plan's instalment schedule")
    instalments.add_argument("plan_id", type=int)
    add_as_of_argument(instalments)
    add_limit_argument(instalments)
    pay = plan.add_parser("pay", help="record a payment against an instalment")
    pay.add_argument("plan_id", type=int)
    pay.add_argument("--sequence", type=int, required=True)
    pay.add_argument("--amount", required=True)
    add_date_argument(pay, "--paid-on")
    cancel = plan.add_parser("cancel", help="cancel an open plan with a reason (manager)")
    cancel.add_argument("plan_id", type=int)
    cancel.add_argument("--reason", required=True)


_SPECS: dict[tuple[str, str], Spec] = (
    spec_table(
        "credit-account",
        (
            ("set", set_credit_account, "owner_id credit_limit terms_days", True),
            ("show", get_credit_account, "owner_id", False),
            ("list", list_credit_accounts, "status limit", False),
            (
                "hold",
                change_credit_status,
                "owner_id reason",
                True,
                {"new_status": "on_hold"},
            ),
            ("release", change_credit_status, "owner_id", True, {"new_status": "active"}),
            ("close", change_credit_status, "owner_id", True, {"new_status": "closed"}),
            ("over-limit", over_limit_accounts, "limit", False),
        ),
    )
    | spec_table(
        "debt",
        (
            ("aged", aged_debt, "owner_id as_of", False),
            ("list", list_aged_debt, "as_of limit", False),
            ("branch-summary", branch_debt_summary, "as_of branch", False),
        ),
    )
    | spec_table(
        "debt-chase",
        (
            (
                "record",
                record_debt_chase,
                (
                    "owner_id channel stage outcome chased_at",
                    "next_action_on override_reason",
                ),
                True,
            ),
            ("list", list_debt_chases, "owner_id limit", False),
            ("due", due_debt_chases, "as_of limit", False),
        ),
    )
    | spec_table(
        "payment-plan",
        (
            ("create", create_payment_plan, "owner_id instalments frequency started_on", True),
            ("show", get_payment_plan, "plan_id as_of", False),
            ("list", list_payment_plans, "owner_id status as_of limit", False),
            ("instalments", list_instalments, "plan_id as_of limit", False),
            ("pay", pay_instalment, "plan_id sequence amount paid_on", True),
            ("cancel", cancel_payment_plan, "plan_id reason", True),
        ),
    )
)

handle = table_handler(_SPECS)
