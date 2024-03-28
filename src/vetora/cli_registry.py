"""CLI surface for owners, animals, staff, rooms and appointments."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_branches import add_branch_option
from vetora.cli_dispatch import Spec, dispatch_table
from vetora.registry import (
    ROOM_KINDS,
    SEXES,
    STAFF_ROLES,
    create_animal,
    create_owner,
    create_room,
    create_staff,
    list_animals,
    list_owners,
    list_rooms,
    list_staff,
)
from vetora.reporting_daily import daily_summary
from vetora.scheduling import (
    STATUSES,
    book_appointment,
    change_status,
    list_appointments,
    reschedule_appointment,
)
from vetora.store import Store
from vetora.waitlist import (
    WAITLIST_STATUSES,
    add_waitlist_entry,
    cancel_waitlist_entry,
    expire_waitlist,
    list_waitlist,
    promote_waitlist_entry,
)


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    owner = commands.add_parser("owner", help="manage animal owners").add_subparsers(
        dest="action", required=True
    )
    add = owner.add_parser("add", help="register an owner")
    add.add_argument("--name", required=True)
    add.add_argument("--email", required=True)
    add.add_argument("--phone")
    add.add_argument("--address")
    listing = owner.add_parser("list", help="list owners")
    listing.add_argument("--search")
    listing.add_argument("--limit", type=int, default=100)

    animal = commands.add_parser("animal", help="manage animals").add_subparsers(
        dest="action", required=True
    )
    add = animal.add_parser("add", help="register an animal")
    add.add_argument("--owner-id", type=int, required=True)
    add.add_argument("--name", required=True)
    add.add_argument("--species", required=True)
    add.add_argument("--breed")
    add.add_argument("--sex", choices=SEXES, default="unknown")
    add.add_argument("--neutered", action="store_true")
    add.add_argument("--birth-date")
    add.add_argument("--microchip")
    add.add_argument("--weight-grams", type=int)
    listing = animal.add_parser("list", help="list animals")
    listing.add_argument("--owner-id", type=int)
    listing.add_argument("--limit", type=int, default=100)

    staff = commands.add_parser("staff", help="manage staff").add_subparsers(
        dest="action", required=True
    )
    add = staff.add_parser("add", help="register a staff member")
    add.add_argument("--name", required=True)
    add.add_argument("--role", choices=STAFF_ROLES, required=True)
    add.add_argument("--email", required=True)
    add.add_argument("--branch", help="home branch code (default MAIN)")
    listing = staff.add_parser("list", help="list staff")
    listing.add_argument("--role", choices=STAFF_ROLES)
    add_branch_option(listing, only=True)

    room = commands.add_parser("room", help="manage rooms").add_subparsers(
        dest="action", required=True
    )
    add = room.add_parser("add", help="register a room")
    add.add_argument("--name", required=True)
    add.add_argument("--kind", choices=ROOM_KINDS, required=True)
    add_branch_option(add)
    listing = room.add_parser("list", help="list rooms")
    add_branch_option(listing, only=True)

    appointment = commands.add_parser(
        "appointment", help="book and track appointments"
    ).add_subparsers(dest="action", required=True)
    book = appointment.add_parser("book", help="book an appointment")
    book.add_argument("--animal-id", type=int, required=True)
    book.add_argument("--veterinarian-id", type=int, required=True)
    book.add_argument("--room-id", type=int, required=True)
    book.add_argument("--starts-at", required=True, help="ISO-8601 with timezone")
    book.add_argument("--duration-minutes", type=int, default=30)
    book.add_argument("--reason", required=True)
    listing = appointment.add_parser("list", help="list appointments")
    listing.add_argument("--status", choices=STATUSES)
    listing.add_argument("--veterinarian-id", type=int)
    listing.add_argument("--date", help="UTC date, YYYY-MM-DD")
    add_branch_option(listing, only=True)
    listing.add_argument("--limit", type=int, default=200)
    for verb, target in (
        ("check-in", "checked_in"),
        ("complete", "completed"),
        ("cancel", "cancelled"),
        ("no-show", "no_show"),
    ):
        step = appointment.add_parser(verb, help=f"mark an appointment {target}")
        step.add_argument("appointment_id", type=int)
        step.set_defaults(target_status=target)
    summary = appointment.add_parser("summary", help="daily counts by status and veterinarian")
    summary.add_argument("--date", required=True, help="UTC date, YYYY-MM-DD")
    move = appointment.add_parser("reschedule", help="move a booked appointment")
    move.add_argument("appointment_id", type=int)
    move.add_argument("--starts-at", required=True, help="ISO-8601 with timezone")
    move.add_argument("--duration-minutes", type=int)

    waitlist = commands.add_parser("waitlist", help="appointment waitlist").add_subparsers(
        dest="action", required=True
    )
    add = waitlist.add_parser("add", help="add an animal to the waitlist")
    add.add_argument("--animal-id", type=int, required=True)
    add.add_argument("--earliest-at", required=True, help="ISO-8601 with timezone")
    add.add_argument("--latest-at", required=True, help="ISO-8601 with timezone")
    add.add_argument("--duration-minutes", type=int, default=30)
    add.add_argument("--reason", required=True)
    add.add_argument("--veterinarian-id", type=int)
    add.add_argument("--room-id", type=int)
    listing = waitlist.add_parser("list", help="list waitlist entries")
    listing.add_argument("--status", choices=WAITLIST_STATUSES, default="waiting")
    listing.add_argument("--limit", type=int, default=200)
    cancel = waitlist.add_parser("cancel", help="cancel a waiting entry")
    cancel.add_argument("entry_id", type=int)
    promote = waitlist.add_parser("promote", help="book a waiting entry into a slot")
    promote.add_argument("entry_id", type=int)
    promote.add_argument("--starts-at", required=True, help="ISO-8601 with timezone")
    promote.add_argument("--veterinarian-id", type=int)
    promote.add_argument("--room-id", type=int)
    expire = waitlist.add_parser("expire", help="expire entries whose window has passed")
    expire.add_argument("--before", required=True, help="ISO-8601 with timezone")


# Dispatch table, as in cli_surgery: (command, action) -> domain
# function, the argparse dests it takes, and whether it is a mutation
# needing the audited actor. Dests that differ from the domain
# parameter name are renamed through _RENAMES; appointment status
# verbs share change_status with their target appended.
_SPECS: dict[tuple[str, str], Spec] = {
    ("owner", "add"): (create_owner, ("name", "email", "phone", "address"), True),
    ("owner", "list"): (list_owners, ("search", "limit"), False),
    ("animal", "add"): (
        create_animal,
        (
            "owner_id",
            "name",
            "species",
            "breed",
            "sex",
            "neutered",
            "birth_date",
            "microchip",
            "weight_grams",
        ),
        True,
    ),
    ("animal", "list"): (list_animals, ("owner_id", "limit"), False),
    ("staff", "add"): (create_staff, ("name", "role", "email", "branch"), True),
    ("staff", "list"): (list_staff, ("role", "branch"), False),
    ("room", "add"): (create_room, ("name", "kind", "branch"), True),
    ("room", "list"): (list_rooms, ("branch",), False),
    ("appointment", "book"): (
        book_appointment,
        ("animal_id", "veterinarian_id", "room_id", "starts_at", "duration_minutes", "reason"),
        True,
    ),
    ("appointment", "list"): (
        list_appointments,
        ("status", "veterinarian_id", "date", "branch", "limit"),
        False,
    ),
    ("appointment", "check-in"): (
        change_status,
        ("appointment_id", "target_status"),
        True,
    ),
    ("appointment", "complete"): (
        change_status,
        ("appointment_id", "target_status"),
        True,
    ),
    ("appointment", "cancel"): (
        change_status,
        ("appointment_id", "target_status"),
        True,
    ),
    ("appointment", "no-show"): (
        change_status,
        ("appointment_id", "target_status"),
        True,
    ),
    ("appointment", "summary"): (daily_summary, ("date",), False),
    ("appointment", "reschedule"): (
        reschedule_appointment,
        ("appointment_id", "starts_at", "duration_minutes"),
        True,
    ),
    ("waitlist", "add"): (
        add_waitlist_entry,
        (
            "animal_id",
            "earliest_at",
            "latest_at",
            "duration_minutes",
            "reason",
            "veterinarian_id",
            "room_id",
        ),
        True,
    ),
    ("waitlist", "list"): (list_waitlist, ("status", "limit"), False),
    ("waitlist", "cancel"): (cancel_waitlist_entry, ("entry_id",), True),
    ("waitlist", "promote"): (
        promote_waitlist_entry,
        ("entry_id", "starts_at", "veterinarian_id", "room_id"),
        True,
    ),
    ("waitlist", "expire"): (expire_waitlist, ("before",), True),
}
_RENAMES = {
    ("owner", "add"): {"name": "full_name"},
    ("staff", "add"): {"name": "full_name"},
    ("appointment", "check-in"): {"target_status": "new_status"},
    ("appointment", "complete"): {"target_status": "new_status"},
    ("appointment", "cancel"): {"target_status": "new_status"},
    ("appointment", "no-show"): {"target_status": "new_status"},
}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    return dispatch_table(store, args, _SPECS, _RENAMES, {"date": "on_date"})
