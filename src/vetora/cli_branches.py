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
from vetora.cli_dispatch import Spec, add_date_argument, add_status_argument, dispatch_table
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
    add_date_argument(summary, "--from", dest="from_date")
    add_date_argument(summary, "--to", dest="to_date")
    listing = branch.add_parser("list", help="list branches, main first")
    add_status_argument(listing, BRANCH_STATUSES)
    for verb, help_text in (
        ("show", "show one branch by code"),
        ("deactivate", "deactivate a branch with no future work"),
        ("activate", "reactivate an inactive branch"),
    ):
        step = branch.add_parser(verb, help=help_text)
        step.add_argument("code", help="branch code, e.g. NORTH")


_SPECS: dict[tuple[str, str], Spec] = {
    ("branch", "add"): (create_branch, ("code", "name", "address", "timezone"), True),
    ("branch", "summary"): (branch_summary, ("from_date", "to_date"), False),
    ("branch", "list"): (list_branches, ("status",), False),
    ("branch", "show"): (get_branch_by_code, ("code",), False),
    ("branch", "deactivate"): (deactivate_branch, ("code",), True),
    ("branch", "activate"): (activate_branch, ("code",), True),
}
_RENAMES = {
    ("branch", "deactivate"): {"code": "ref"},
    ("branch", "activate"): {"code": "ref"},
}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    return dispatch_table(store, args, _SPECS, _RENAMES)
