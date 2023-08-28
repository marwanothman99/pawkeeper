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
from vetora.reporting import occupancy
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
    add.add_argument("--branch", help="branch code (default MAIN)")
    listing = kennel.add_parser("list", help="list kennels")
    listing.add_argument("--branch", help="only this branch code")
    occ = kennel.add_parser("occupancy", help="animals present per kennel on a date")
    occ.add_argument("--date", required=True, help="UTC date, YYYY-MM-DD")
    occ.add_argument("--branch", help="only this branch code")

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
    listing.add_argument("--branch", help="only this branch code")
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


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    if args.command == "kennel" and args.action == "add":
        return create_kennel(
            store,
            actor=args.actor,
            name=args.name,
            capacity=args.capacity,
            max_weight_grams=args.max_weight_grams,
            isolation=args.isolation,
            branch=args.branch,
        )
    if args.command == "kennel" and args.action == "list":
        return list_kennels(store, branch=args.branch)
    if args.command == "kennel":
        return occupancy(store, on_date=args.date, branch=args.branch)
    if args.command == "boarding" and args.action == "reserve":
        return reserve_stay(
            store,
            actor=args.actor,
            animal_id=args.animal_id,
            kennel_id=args.kennel_id,
            starts_at=args.starts_at,
            ends_at=args.ends_at,
            feeding_notes=args.feeding_notes,
            medication_notes=args.medication_notes,
        )
    if args.command == "boarding" and args.action == "list":
        return list_stays(
            store,
            kennel_id=args.kennel_id,
            status=args.status,
            overlapping_date=args.date,
            branch=args.branch,
            limit=args.limit,
        )
    if args.command == "boarding":
        return change_stay_status(
            store,
            actor=args.actor,
            stay_id=args.stay_id,
            new_status=args.target_status,
            at=args.at,
        )
    return None
