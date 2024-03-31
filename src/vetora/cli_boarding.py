"""CLI surface for boarding; parsing and formatting only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.boarding import (
    STAY_STATUSES,
    change_stay_status,
    create_kennel,
    list_kennels,
    list_stays,
    reserve_stay,
)
from vetora.cli_branches import add_branch_option
from vetora.cli_dispatch import Spec, dispatch_table
from vetora.reporting_daily import occupancy
from vetora.store import Store


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    kennel = commands.add_parser("kennel", help="boarding kennels").add_subparsers(
        dest="action", required=True
    )
    add = kennel.add_parser("add", help="add a kennel")
    add.add_argument("--name", required=True)
    add.add_argument("--capacity", type=int, required=True)
    add.add_argument("--max-weight-grams", type=int)
    add.add_argument("--isolation", action="store_true")
    add_branch_option(add)
    listing = kennel.add_parser("list", help="list kennels")
    add_branch_option(listing, only=True)
    occ = kennel.add_parser("occupancy", help="animals present per kennel on a date")
    occ.add_argument("--date", required=True, help="UTC date, YYYY-MM-DD")
    add_branch_option(occ, only=True)

    boarding = commands.add_parser("boarding", help="boarding stays").add_subparsers(
        dest="action", required=True
    )
    reserve = boarding.add_parser("reserve", help="reserve a stay")
    reserve.add_argument("--animal-id", type=int, required=True)
    reserve.add_argument("--kennel-id", type=int, required=True)
    reserve.add_argument("--starts-at", required=True, help="ISO-8601 with timezone")
    reserve.add_argument("--ends-at", required=True, help="ISO-8601 with timezone")
    reserve.add_argument("--feeding-notes")
    reserve.add_argument("--medication-notes")
    listing = boarding.add_parser("list", help="list stays")
    listing.add_argument("--kennel-id", type=int)
    listing.add_argument("--status", choices=STAY_STATUSES)
    listing.add_argument("--date", help="UTC date the stay overlaps, YYYY-MM-DD")
    add_branch_option(listing, only=True)
    listing.add_argument("--limit", type=int, default=200)
    for verb, target in (
        ("check-in", "checked_in"),
        ("check-out", "checked_out"),
        ("cancel", "cancelled"),
    ):
        step = boarding.add_parser(verb, help=f"mark a stay {target}")
        step.add_argument("stay_id", type=int)
        step.add_argument("--at", help="ISO-8601 with timezone")
        step.set_defaults(target_status=target)


# Dispatch table: (command, action) -> domain function, dests, mutation.
# Stay status verbs carry their target in the parser defaults.
_SPECS: dict[tuple[str, str], Spec] = {
    ("kennel", "add"): (
        create_kennel,
        ("name", "capacity", "max_weight_grams", "isolation", "branch"),
        True,
    ),
    ("kennel", "list"): (list_kennels, ("branch",), False),
    ("kennel", "occupancy"): (occupancy, ("date", "branch"), False),
    ("boarding", "reserve"): (
        reserve_stay,
        ("animal_id", "kennel_id", "starts_at", "ends_at", "feeding_notes", "medication_notes"),
        True,
    ),
    ("boarding", "list"): (
        list_stays,
        ("kennel_id", "status", "date", "branch", "limit"),
        False,
    ),
    ("boarding", "check-in"): (change_stay_status, ("stay_id", "target_status", "at"), True),
    ("boarding", "check-out"): (change_stay_status, ("stay_id", "target_status", "at"), True),
    ("boarding", "cancel"): (change_stay_status, ("stay_id", "target_status", "at"), True),
}
_RENAMES = {
    ("kennel", "occupancy"): {"date": "on_date"},
    ("boarding", "list"): {"date": "overlapping_date"},
    ("boarding", "check-in"): {"target_status": "new_status"},
    ("boarding", "check-out"): {"target_status": "new_status"},
    ("boarding", "cancel"): {"target_status": "new_status"},
}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    return dispatch_table(store, args, _SPECS, _RENAMES)
