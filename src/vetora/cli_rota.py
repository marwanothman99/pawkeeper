"""CLI surface for staff rotas; parsing and formatting only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_branches import add_branch_option
from vetora.registry import STAFF_ROLES
from vetora.rota import (
    SHIFT_STATUSES,
    WEEK_STATUSES,
    list_weeks,
    publish_week,
    set_rota_enforcement,
)
from vetora.rota_report import coverage_report, staff_hours_report
from vetora.rota_shifts import (
    cancel_shift,
    complete_shift,
    create_shift,
    get_shift,
    list_shifts,
    update_shift,
)
from vetora.rota_swaps import (
    SWAP_STATUSES,
    cancel_swap,
    decide_swap,
    get_swap,
    list_swaps,
    request_swap,
    respond_swap,
)
from vetora.store import Store


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    rota = commands.add_parser("rota", help="staff rotas and shifts").add_subparsers(
        dest="action", required=True
    )
    add = rota.add_parser("add", help="plan a shift for a staff member at a branch")
    add.add_argument("--staff-id", type=int, required=True)
    add_branch_option(add)
    add.add_argument("--starts-at", required=True, help="ISO-8601 with timezone")
    add.add_argument("--ends-at", required=True, help="ISO-8601 with timezone")
    add.add_argument("--role", choices=STAFF_ROLES, help="role on shift (default: their role)")
    listing = rota.add_parser("list", help="list shifts")
    add_branch_option(listing, only=True)
    listing.add_argument("--staff-id", type=int)
    listing.add_argument("--status", choices=SHIFT_STATUSES)
    listing.add_argument("--from", dest="from_date", help="YYYY-MM-DD")
    listing.add_argument("--to", dest="to_date", help="YYYY-MM-DD")
    listing.add_argument("--limit", type=int, default=500)
    show = rota.add_parser("show", help="show one shift")
    show.add_argument("shift_id", type=int)
    update = rota.add_parser("update", help="move a planned shift")
    update.add_argument("shift_id", type=int)
    update.add_argument("--starts-at", required=True, help="ISO-8601 with timezone")
    update.add_argument("--ends-at", required=True, help="ISO-8601 with timezone")
    cancel = rota.add_parser("cancel", help="cancel a shift with a reason")
    cancel.add_argument("shift_id", type=int)
    cancel.add_argument("--reason", required=True)
    complete = rota.add_parser("complete", help="mark an ended published shift completed")
    complete.add_argument("shift_id", type=int)
    weeks = rota.add_parser("weeks", help="list rota weeks")
    add_branch_option(weeks, only=True)
    weeks.add_argument("--status", choices=WEEK_STATUSES)
    publish = rota.add_parser("publish", help="publish a branch's draft rota week")
    add_branch_option(publish)
    publish.add_argument("--week", required=True, help="any date in the week, YYYY-MM-DD")
    enforcement = rota.add_parser(
        "enforcement", help="switch rota enforcement for a branch on or off"
    )
    enforcement.add_argument("code", help="branch code, e.g. NORTH")
    enforcement.add_argument("state", choices=("on", "off"))
    coverage = rota.add_parser("coverage", help="vet cover and gaps per branch and day")
    coverage.add_argument("--from", dest="from_date", required=True, help="YYYY-MM-DD")
    coverage.add_argument("--to", dest="to_date", required=True, help="YYYY-MM-DD")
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
    listing.add_argument("--status", choices=SWAP_STATUSES)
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


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    if args.command != "rota":
        return None
    action = args.action
    if action == "add":
        return create_shift(
            store,
            actor=args.actor,
            staff_id=args.staff_id,
            branch=args.branch,
            starts_at=args.starts_at,
            ends_at=args.ends_at,
            role_on_shift=args.role,
        )
    if action == "list":
        return list_shifts(
            store,
            branch=args.branch,
            staff_id=args.staff_id,
            status=args.status,
            from_date=args.from_date,
            to_date=args.to_date,
            limit=args.limit,
        )
    if action == "show":
        return get_shift(store, args.shift_id)
    if action == "update":
        return update_shift(
            store,
            actor=args.actor,
            shift_id=args.shift_id,
            starts_at=args.starts_at,
            ends_at=args.ends_at,
        )
    if action == "cancel":
        return cancel_shift(store, actor=args.actor, shift_id=args.shift_id, reason=args.reason)
    if action == "complete":
        return complete_shift(store, actor=args.actor, shift_id=args.shift_id)
    if action == "weeks":
        return list_weeks(store, branch=args.branch, status=args.status)
    if action == "publish":
        return publish_week(store, actor=args.actor, branch=args.branch, week_start=args.week)
    if action == "enforcement":
        return set_rota_enforcement(
            store, actor=args.actor, branch=args.code, enabled=args.state == "on"
        )
    if action == "coverage":
        return coverage_report(
            store, from_date=args.from_date, to_date=args.to_date, branch=args.branch
        )
    if action == "hours":
        return staff_hours_report(store, week_start=args.week, branch=args.branch)
    return _handle_swap(store, args)


def _handle_swap(store: Store, args: argparse.Namespace) -> Any:
    if args.action == "swap-request":
        return request_swap(
            store,
            actor=args.actor,
            shift_id=args.shift_id,
            counterpart_shift_id=args.counterpart_shift_id,
            reason=args.reason,
        )
    if args.action == "swaps":
        return list_swaps(store, status=args.status, staff_id=args.staff_id)
    if args.action == "swap-show":
        return get_swap(store, args.swap_id)
    if args.action == "swap-respond":
        return respond_swap(
            store,
            actor=args.actor,
            swap_id=args.swap_id,
            staff_id=args.staff_id,
            accept=args.accept,
        )
    if args.action == "swap-cancel":
        return cancel_swap(store, actor=args.actor, swap_id=args.swap_id, staff_id=args.staff_id)
    return decide_swap(
        store, actor=args.actor, swap_id=args.swap_id, approve=args.action == "swap-approve"
    )
