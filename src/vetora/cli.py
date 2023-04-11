"""Thin CLI: parse arguments, call the domain, format the answer.

Every handler follows the exit-status contract in ``vetora.errors``:
0 answered, 1 negative/partial answer, 2 unusable input or environment.
``--json`` switches any command to machine-readable output, including errors.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from vetora import (
    __version__,
    cli_billing,
    cli_boarding,
    cli_clinical,
    cli_inventory,
    cli_reporting,
    cli_transfer,
)
from vetora.backup import restore_database
from vetora.errors import VetoraError
from vetora.health import health_report
from vetora.observability import LOG_FORMATS, LOG_LEVELS, configure_logging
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
from vetora.scheduling import (
    STATUSES,
    book_appointment,
    change_status,
    daily_summary,
    list_appointments,
)
from vetora.store import Store

DEFAULT_DB = "vetora.db"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vetora",
        description="Operations CLI for veterinary practice networks.",
    )
    parser.add_argument("--version", action="version", version=f"vetora {__version__}")
    parser.add_argument(
        "--db",
        default=os.environ.get("VETORA_DB", DEFAULT_DB),
        help=f"database path (default {DEFAULT_DB}, or $VETORA_DB)",
    )
    parser.add_argument("--json", action="store_true", help="emit JSON instead of text")
    parser.add_argument(
        "--actor",
        default=os.environ.get("VETORA_ACTOR", ""),
        help="who is making the change (audited; or $VETORA_ACTOR)",
    )
    parser.add_argument(
        "--log-level",
        choices=LOG_LEVELS,
        default=os.environ.get("VETORA_LOG_LEVEL", "WARNING").upper(),
        help="log verbosity (or $VETORA_LOG_LEVEL)",
    )
    parser.add_argument(
        "--log-format",
        choices=LOG_FORMATS,
        default=os.environ.get("VETORA_LOG_FORMAT", "text").lower(),
        help="text or structured JSON logs on stderr (or $VETORA_LOG_FORMAT)",
    )
    parser.add_argument(
        "--log-file",
        default=os.environ.get("VETORA_LOG_FILE"),
        help="write logs to this file instead of stderr (or $VETORA_LOG_FILE)",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("init", help="create or migrate the database")
    commands.add_parser("health", help="check database integrity, schema and counts")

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
    listing = staff.add_parser("list", help="list staff")
    listing.add_argument("--role", choices=STAFF_ROLES)

    room = commands.add_parser("room", help="manage rooms").add_subparsers(
        dest="action", required=True
    )
    add = room.add_parser("add", help="register a room")
    add.add_argument("--name", required=True)
    add.add_argument("--kind", choices=ROOM_KINDS, required=True)
    room.add_parser("list", help="list rooms")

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
    cli_clinical.add_commands(commands)
    cli_billing.add_commands(commands)
    cli_boarding.add_commands(commands)
    cli_inventory.add_commands(commands)
    cli_transfer.add_commands(commands)
    cli_reporting.add_commands(commands)
    return parser


def _render(payload: Any, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
        return
    if isinstance(payload, list):
        if not payload:
            print("(none)")
            return
        for item in payload:
            print(_line(item))
        return
    if isinstance(payload, dict) and "by_status" in payload:
        print(f"date: {payload['date']}")
        for status, total in payload["by_status"].items():
            print(f"  {status}: {total}")
        for vet in payload["by_veterinarian"]:
            print(
                f"  {vet['veterinarian_name']}: {vet['appointments']} appointments,"
                f" {vet['booked_minutes']} booked minutes"
            )
        return
    if isinstance(payload, dict) and any(
        isinstance(value, dict | list) for value in payload.values()
    ):
        for key, value in payload.items():
            if isinstance(value, list):
                print(f"{key}:")
                for item in value:
                    print(f"  {_line(item) if isinstance(item, dict) else item}")
                if not value:
                    print("  (none)")
            elif isinstance(value, dict):
                print(f"{key}: {_line(value)}")
            elif value is not None:
                print(f"{key}={value}")
        return
    print(_line(payload))


def _line(item: dict[str, Any]) -> str:
    parts = [f"{key}={value}" for key, value in item.items() if value is not None]
    return "  ".join(parts)


def run(args: argparse.Namespace) -> Any:
    if args.command == "restore":
        # Restore replaces the file, so it must not open (and thereby
        # create) the database first.
        return restore_database(
            database_path=args.db, backup_path=args.backup_path, force=args.force
        )
    with Store(Path(args.db)) as store:
        if args.command == "init":
            return {"database": args.db, "schema_version": store.schema_version}
        if args.command == "health":
            return health_report(store)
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
                store, actor=args.actor, full_name=args.name, role=args.role, email=args.email
            )
        if args.command == "staff":
            return list_staff(store, role=args.role)
        if args.command == "room" and args.action == "add":
            return create_room(store, actor=args.actor, name=args.name, kind=args.kind)
        if args.command == "room":
            return list_rooms(store)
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
                limit=args.limit,
            )
        if args.command == "appointment" and args.action == "summary":
            return daily_summary(store, on_date=args.date)
        if args.command == "appointment":
            return change_status(
                store,
                actor=args.actor,
                appointment_id=args.appointment_id,
                new_status=args.target_status,
            )
        for module in (
            cli_clinical,
            cli_billing,
            cli_boarding,
            cli_inventory,
            cli_reporting,
            cli_transfer,
        ):
            handled = module.handle(store, args)
            if handled is not None:
                return handled
    raise AssertionError(f"unhandled command {args.command!r}")  # pragma: no cover


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    started = time.monotonic()
    try:
        logger = configure_logging(
            level=args.log_level, log_format=args.log_format, log_file=args.log_file
        )
    except VetoraError as error:
        print(f"error [{error.code}]: {error.message}", file=sys.stderr)
        return error.exit_status
    try:
        payload = run(args)
    except VetoraError as error:
        logger.info(
            "command failed",
            extra={
                "command": args.command,
                "exit_status": error.exit_status,
                "duration_ms": round((time.monotonic() - started) * 1000),
                "error_code": error.code,
            },
        )
        if args.json:
            print(json.dumps(error.as_dict(), indent=2, sort_keys=True), file=sys.stderr)
        else:
            print(f"error [{error.code}]: {error.message}", file=sys.stderr)
        return error.exit_status
    exit_status = 0
    if args.command == "health" and isinstance(payload, dict) and payload.get("status") != "ok":
        exit_status = 1
    if isinstance(payload, dict) and int(payload.get("failed", 0) or 0) > 0:
        # A partial import is a negative/partial answer, never success.
        exit_status = 1
    logger.info(
        "command completed",
        extra={
            "command": args.command,
            "exit_status": exit_status,
            "duration_ms": round((time.monotonic() - started) * 1000),
        },
    )
    _render(payload, as_json=args.json)
    return exit_status


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
