"""CLI surface for home visits; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_dispatch import (
    Spec,
    add_animal_argument,
    add_as_of_argument,
    add_date_argument,
    add_group,
    add_instant_argument,
    add_limit_argument,
    add_status_argument,
    table_handler,
)
from vetora.home_visit_lifecycle import transition_home_visit
from vetora.home_visit_reporting import branch_workload, staff_workload
from vetora.home_visits import (
    STATUSES,
    get_home_visit,
    list_home_visits,
    overdue_follow_ups,
    schedule_home_visit,
    upcoming_home_visits,
)

# Verb -> (status it sets, extra arguments beyond the visit id).
_TRANSITION_VERBS: dict[str, tuple[str, tuple[str, ...]]] = {
    "depart": ("en_route", ("at",)),
    "arrive": ("in_progress", ("at",)),
    "complete": (
        "completed",
        ("findings", "follow_up_by", "travel_distance_metres", "travel_minutes", "at"),
    ),
    "cancel": ("cancelled", ("reason", "at")),
    "no-show": ("no_show", ("reason", "at")),
}


def _add_travel_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--travel-distance-metres", type=int, help="0-500000")
    parser.add_argument("--travel-minutes", type=int, help="0-720")


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    visit = add_group(commands, "home-visit", "home visits to clients' animals")
    add = visit.add_parser("add", help="schedule a home visit")
    add_animal_argument(add, required=True)
    add.add_argument("--staff-id", type=int, required=True, help="assigned staff id")
    add_instant_argument(add, "--scheduled-start", required=True)
    add_instant_argument(add, "--scheduled-end", required=True)
    add.add_argument("--reason", required=True)
    add.add_argument("--owner-id", type=int, help="must be the animal's owner")
    add.add_argument("--branch", help="dispatching branch code (default: staff home branch)")
    add.add_argument("--address", help="visit address (default: owner's address on file)")
    add.add_argument("--address-notes", help="access notes for the address")
    _add_travel_arguments(add)
    add.add_argument("--visit-fee", help="quoted fee, e.g. 45.00")
    add.add_argument("--notes")
    listing = visit.add_parser("list", help="list home visits, scheduled start first")
    add_animal_argument(listing)
    listing.add_argument("--staff-id", type=int)
    listing.add_argument("--branch", help="branch code")
    add_status_argument(listing, STATUSES)
    add_limit_argument(listing)
    show = visit.add_parser("show", help="show one home visit and its outcome")
    show.add_argument("visit_id", type=int)
    for verb in _TRANSITION_VERBS:
        step = visit.add_parser(verb, help=f"{verb} a home visit")
        step.add_argument("visit_id", type=int)
        if verb == "complete":
            step.add_argument("--findings", required=True)
            add_date_argument(step, "--follow-up-by")
            _add_travel_arguments(step)
        if verb in ("cancel", "no-show"):
            step.add_argument("--reason", required=True)
        add_instant_argument(step, "--at")
    upcoming = visit.add_parser("upcoming", help="visits still to happen in the horizon")
    add_instant_argument(upcoming, "--as-of")
    upcoming.add_argument("--days", type=int, default=14, help="horizon in days (default 14)")
    add_limit_argument(upcoming)
    overdue = visit.add_parser(
        "follow-up-overdue", help="completed visits whose follow-up date has arrived"
    )
    add_as_of_argument(overdue)
    add_limit_argument(overdue)
    for verb, noun in (("staff-workload", "staff member"), ("branch-workload", "branch")):
        workload = visit.add_parser(verb, help=f"home visit workload per {noun}")
        add_date_argument(workload, "--from", dest="from_date")
        add_date_argument(workload, "--to", dest="to_date")


_SPECS: dict[tuple[str, str], Spec] = {
    ("home-visit", "add"): (
        schedule_home_visit,
        (
            "animal_id",
            "staff_id",
            "scheduled_start",
            "scheduled_end",
            "reason",
            "owner_id",
            "branch",
            "address",
            "address_notes",
            "travel_distance_metres",
            "travel_minutes",
            "visit_fee",
            "notes",
        ),
        True,
    ),
    ("home-visit", "list"): (
        list_home_visits,
        ("animal_id", "staff_id", "branch", "status", "limit"),
        False,
    ),
    ("home-visit", "show"): (get_home_visit, ("visit_id",), False),
    **{
        ("home-visit", verb): (
            transition_home_visit,
            ("visit_id", *extra),
            True,
            {"new_status": status},
        )
        for verb, (status, extra) in _TRANSITION_VERBS.items()
    },
    ("home-visit", "upcoming"): (upcoming_home_visits, ("as_of", "days", "limit"), False),
    ("home-visit", "follow-up-overdue"): (overdue_follow_ups, ("as_of", "limit"), False),
    ("home-visit", "staff-workload"): (staff_workload, ("from_date", "to_date"), False),
    ("home-visit", "branch-workload"): (branch_workload, ("from_date", "to_date"), False),
}

# The address flag is the client's address; the domain names the
# snapshot ``visit_address`` so the record field reads unambiguously.
_RENAMES = {"address": "visit_address"}

handle = table_handler(_SPECS, extra_renames=_RENAMES)
