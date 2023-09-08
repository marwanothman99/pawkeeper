"""CLI surface for branches; parsing and formatting only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.branches import (
    BRANCH_STATUSES,
    activate_branch,
    branch_summary,
    create_branch,
    deactivate_branch,
    get_branch_by_code,
    list_branches,
)
from vetora.store import Store


def add_branch_option(parser: argparse.ArgumentParser, *, only: bool = False) -> None:
    """The shared ``--branch CODE`` flag: a filter (``only``) or the
    branch a new record belongs to, defaulting to MAIN."""
    parser.add_argument(
        "--branch", help="only this branch code" if only else "branch code (default MAIN)"
    )


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    branch = commands.add_parser("branch", help="practice branches (sites)").add_subparsers(
        dest="action", required=True
    )
    add = branch.add_parser("add", help="add a branch")
    add.add_argument("--code", required=True, help="short unique code, e.g. NORTH")
    add.add_argument("--name", required=True)
    add.add_argument("--address")
    add.add_argument("--timezone", default="UTC", help="IANA name, e.g. Europe/London")
    summary = branch.add_parser("summary", help="counts, appointments and revenue per branch")
    summary.add_argument("--from", dest="from_date", help="YYYY-MM-DD")
    summary.add_argument("--to", dest="to_date", help="YYYY-MM-DD")
    listing = branch.add_parser("list", help="list branches, main first")
    listing.add_argument("--status", choices=BRANCH_STATUSES)
    for verb, help_text in (
        ("show", "show one branch by code"),
        ("deactivate", "deactivate a branch with no future work"),
        ("activate", "reactivate an inactive branch"),
    ):
        step = branch.add_parser(verb, help=help_text)
        step.add_argument("code", help="branch code, e.g. NORTH")


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    if args.command != "branch":
        return None
    if args.action == "add":
        return create_branch(
            store,
            actor=args.actor,
            code=args.code,
            name=args.name,
            address=args.address,
            timezone=args.timezone,
        )
    if args.action == "summary":
        return branch_summary(store, from_date=args.from_date, to_date=args.to_date)
    if args.action == "list":
        return list_branches(store, status=args.status)
    if args.action == "show":
        return get_branch_by_code(store, args.code)
    if args.action == "deactivate":
        return deactivate_branch(store, actor=args.actor, ref=args.code)
    return activate_branch(store, actor=args.actor, ref=args.code)
