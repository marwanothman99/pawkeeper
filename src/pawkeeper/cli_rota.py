"""CLI surface for staff rotas; parsing and formatting only."""

from __future__ import annotations

import argparse
from typing import Any

from pawkeeper.cli_branches import add_branch_option
from pawkeeper.cli_dispatch import (
    Spec,
    add_instant_argument,
    add_limit_argument,
    add_period_arguments,
    add_status_argument,
    spec_table,
    table_handler,
)
from pawkeeper.registry import STAFF_ROLES
from pawkeeper.rota import (
    SHIFT_STATUSES,
    WEEK_STATUSES,
    list_weeks,
    publish_week,
    set_rota_enforcement,
)
from pawkeeper.rota_report import coverage_report, staff_hours_report
from pawkeeper.rota_shifts import (
    cancel_shift,
    complete_shift,
    create_shift,
    get_shift,
    list_shifts,
    update_shift,
)
from pawkeeper.rota_swaps import (
    SWAP_STATUSES,
    cancel_swap,
    decide_swap,
    get_swap,
    list_swaps,
    request_swap,
    respond_swap,
)
from pawkeeper.store import Store


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    rota = commands.add_parser("rota", help="staff rotas and shifts").add_subparsers(
        dest="action", required=True
    )
    add = rota.add_parser("add", help="plan a shift for a staff member at a branch")
    add.add_argument("--staff-id", type=int, required=True)
    add_branch_option(add)
    add_instant_argument(add, "--starts-at", required=True)
    add_instant_argument(add, "--ends-at", required=True)
    add.add_argument("--role", choices=STAFF_ROLES, help="role on shift (default: their role)")
    listing = rota.add_parser("list", help="list shifts")
    add_branch_option(listing, only=True)
    listing.add_argument("--staff-id", type=int)
    add_status_argument(listing, SHIFT_STATUSES)
    add_period_arguments(listing)
    add_limit_argument(listing, default=500)
    show = rota.add_parser("show", help="show one shift")
    show.add_argument("shift_id", type=int)
    update = rota.add_parser("update", help="move a planned shift")
    update.add_argument("shift_id", type=int)
    add_instant_argument(update, "--starts-at", required=True)
    add_instant_argument(update, "--ends-at", required=True)
    cancel = rota.add_parser("cancel", help="cancel a shift with a reason")
    cancel.add_argument("shift_id", type=int)
    cancel.add_argument("--reason", required=True)
    complete = rota.add_parser("complete", help="mark an ended published shift completed")
    complete.add_argument("shift_id", type=int)
    weeks = rota.add_parser("weeks", help="list rota weeks")
    add_branch_option(weeks, only=True)
    add_status_argument(weeks, WEEK_STATUSES)
    publish = rota.add_parser("publish", help="publish a branch's draft rota week")
    add_branch_option(publish)
    publish.add_argument("--week", required=True, help="any date in the week, YYYY-MM-DD")
    enforcement = rota.add_parser(
        "enforcement", help="switch rota enforcement for a branch on or off"
    )
    enforcement.add_argument("code", help="branch code, e.g. NORTH")
    enforcement.add_argument("state", choices=("on", "off"))
    coverage = rota.add_parser("coverage", help="vet cover and gaps per branch and day")
    add_period_arguments(coverage, required=True)
    add_branch_option(coverage, only=True)
    hours = rota.add_parser("hours", help="rostered hours and overtime for one week")
    hours.add_argument("--week", required=True, help="any date in the week, YYYY-MM-DD")
    add_branch_option(hours, only=True)
    _add_swap_commands(rota)


def _add_swap_commands(rota: argparse._SubParsersAction[Any]) -> None:
    request = rota.add_parser("swap-request", help="request exchanging two published shifts")
    request.add_argument("--shift-id", type=int, required=True)
    request.add_argument("--counterpart-shift-id", type=int, required=True)
    request.add_argument("--reason")
    listing = rota.add_parser("swaps", help="list shift swaps")
    add_status_argument(listing, SWAP_STATUSES)
    listing.add_argument("--staff-id", type=int)
    show = rota.add_parser("swap-show", help="show one shift swap")
    show.add_argument("swap_id", type=int)
    respond = rota.add_parser("swap-respond", help="counterpart accepts or declines a swap")
    respond.add_argument("swap_id", type=int)
    respond.add_argument("--staff-id", type=int, required=True, help="the counterpart")
    choice = respond.add_mutually_exclusive_group(required=True)
    choice.add_argument("--accept", action="store_true")
    choice.add_argument("--decline", action="store_true")
    cancel = rota.add_parser("swap-cancel", help="requester cancels a pending swap")
    cancel.add_argument("swap_id", type=int)
    cancel.add_argument("--staff-id", type=int, required=True, help="the requester")
    for verb, help_text in (
        ("swap-approve", "manager approves a swap both parties accepted"),
        ("swap-reject", "manager rejects a swap both parties accepted"),
    ):
        step = rota.add_parser(verb, help=help_text)
        step.add_argument("swap_id", type=int)


def _set_enforcement(store: Store, *, actor: str, code: str, state: str) -> Any:
    return set_rota_enforcement(store, actor=actor, branch=code, enabled=state == "on")


_SPECS: dict[tuple[str, str], Spec] = spec_table(
    "rota",
    (
        ("add", create_shift, "staff_id branch starts_at ends_at role", True),
        ("list", list_shifts, "branch staff_id status from_date to_date limit", False),
        ("show", get_shift, "shift_id", False),
        ("update", update_shift, "shift_id starts_at ends_at", True),
        ("cancel", cancel_shift, "shift_id reason", True),
        ("complete", complete_shift, "shift_id", True),
        ("weeks", list_weeks, "branch status", False),
        ("publish", publish_week, "branch week", True),
        ("enforcement", _set_enforcement, "code state", True),
        ("coverage", coverage_report, "from_date to_date branch", False),
        ("hours", staff_hours_report, "week branch", False),
        ("swap-request", request_swap, "shift_id counterpart_shift_id reason", True),
        ("swaps", list_swaps, "status staff_id", False),
        ("swap-show", get_swap, "swap_id", False),
        ("swap-respond", respond_swap, "swap_id staff_id accept", True),
        ("swap-cancel", cancel_swap, "swap_id staff_id", True),
        ("swap-approve", decide_swap, "swap_id", True, {"approve": True}),
        ("swap-reject", decide_swap, "swap_id", True, {"approve": False}),
    ),
)
_RENAMES = {
    ("rota", "add"): {"role": "role_on_shift"},
    ("rota", "publish"): {"week": "week_start"},
    ("rota", "hours"): {"week": "week_start"},
}


handle = table_handler(_SPECS, _RENAMES)
