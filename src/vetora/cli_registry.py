"""CLI surface for owners, animals, staff, rooms and appointments."""

from __future__ import annotations

import argparse
from typing import Any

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
from vetora.reporting import daily_summary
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
    listing.add_argument("--branch", help="only this branch code")

    room = commands.add_parser("room", help="manage rooms").add_subparsers(
        dest="action", required=True
    )
    add = room.add_parser("add", help="register a room")
    add.add_argument("--name", required=True)
    add.add_argument("--kind", choices=ROOM_KINDS, required=True)
    add.add_argument("--branch", help="branch code (default MAIN)")
    listing = room.add_parser("list", help="list rooms")
    listing.add_argument("--branch", help="only this branch code")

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
    listing.add_argument("--branch", help="only this branch code")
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


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    if args.command not in ("owner", "animal", "staff", "room", "appointment", "waitlist"):
        return None
    if args.command == "owner" and args.action == "add":
        return create_owner(
            store,
            actor=args.actor,
            full_name=args.name,
            email=args.email,
            phone=args.phone,
            address=args.address,
        )
    if args.command == "owner":
        return list_owners(store, search=args.search, limit=args.limit)
    if args.command == "animal" and args.action == "add":
        return create_animal(
            store,
            actor=args.actor,
            owner_id=args.owner_id,
            name=args.name,
            species=args.species,
            breed=args.breed,
            sex=args.sex,
            neutered=args.neutered,
            birth_date=args.birth_date,
            microchip=args.microchip,
            weight_grams=args.weight_grams,
        )
    if args.command == "animal":
        return list_animals(store, owner_id=args.owner_id, limit=args.limit)
    if args.command == "staff" and args.action == "add":
        return create_staff(
            store,
            actor=args.actor,
            full_name=args.name,
            role=args.role,
            email=args.email,
            branch=args.branch,
        )
    if args.command == "staff":
        return list_staff(store, role=args.role, branch=args.branch)
    if args.command == "room" and args.action == "add":
        return create_room(
            store, actor=args.actor, name=args.name, kind=args.kind, branch=args.branch
        )
    if args.command == "room":
        return list_rooms(store, branch=args.branch)
    if args.command == "appointment" and args.action == "book":
        return book_appointment(
            store,
            actor=args.actor,
            animal_id=args.animal_id,
            veterinarian_id=args.veterinarian_id,
            room_id=args.room_id,
            starts_at=args.starts_at,
            duration_minutes=args.duration_minutes,
            reason=args.reason,
        )
    if args.command == "appointment" and args.action == "list":
        return list_appointments(
            store,
            status=args.status,
            veterinarian_id=args.veterinarian_id,
            on_date=args.date,
            branch=args.branch,
            limit=args.limit,
        )
    if args.command == "appointment" and args.action == "summary":
        return daily_summary(store, on_date=args.date)
    if args.command == "appointment" and args.action == "reschedule":
        return reschedule_appointment(
            store,
            actor=args.actor,
            appointment_id=args.appointment_id,
            starts_at=args.starts_at,
            duration_minutes=args.duration_minutes,
        )
    if args.command == "appointment":
        return change_status(
            store,
            actor=args.actor,
            appointment_id=args.appointment_id,
            new_status=args.target_status,
        )
    if args.command == "waitlist" and args.action == "add":
        return add_waitlist_entry(
            store,
            actor=args.actor,
            animal_id=args.animal_id,
            earliest_at=args.earliest_at,
            latest_at=args.latest_at,
            duration_minutes=args.duration_minutes,
            reason=args.reason,
            veterinarian_id=args.veterinarian_id,
            room_id=args.room_id,
        )
    if args.command == "waitlist" and args.action == "list":
        return list_waitlist(store, status=args.status, limit=args.limit)
    if args.command == "waitlist" and args.action == "cancel":
        return cancel_waitlist_entry(store, actor=args.actor, entry_id=args.entry_id)
    if args.command == "waitlist" and args.action == "promote":
        return promote_waitlist_entry(
            store,
            actor=args.actor,
            entry_id=args.entry_id,
            starts_at=args.starts_at,
            veterinarian_id=args.veterinarian_id,
            room_id=args.room_id,
        )
    if args.command == "waitlist":
        return expire_waitlist(store, actor=args.actor, before=args.before)
    return None  # pragma: no cover - argparse restricts actions
