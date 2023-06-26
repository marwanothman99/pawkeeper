"""CLI surface for registered actors and strict-actor settings."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.errors import ValidationError
from vetora.permissions import (
    ACTOR_ROLES,
    create_actor,
    deactivate_actor,
    list_actors,
    set_strict_actor,
    strict_actor_enabled,
)
from vetora.store import Store


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    actor = commands.add_parser("actor", help="registered actors and roles").add_subparsers(
        dest="action", required=True
    )
    add = actor.add_parser("add", help="register an actor with a role")
    add.add_argument("--name", required=True)
    add.add_argument("--role", choices=ACTOR_ROLES, required=True)
    add.add_argument("--staff-id", type=int)
    actor.add_parser("list", help="list registered actors")
    deactivate = actor.add_parser("deactivate", help="deactivate an actor")
    deactivate.add_argument("name")

    settings = commands.add_parser("settings", help="clinic settings").add_subparsers(
        dest="action", required=True
    )
    strict = settings.add_parser("strict-actor", help="show or set strict-actor mode")
    strict.add_argument("--on", action="store_true", help="enable strict mode")
    strict.add_argument("--off", action="store_true", help="disable strict mode")


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    if args.command == "actor" and args.action == "add":
        return create_actor(
            store, actor=args.actor, name=args.name, role=args.role, staff_id=args.staff_id
        )
    if args.command == "actor" and args.action == "list":
        return list_actors(store)
    if args.command == "actor":
        return deactivate_actor(store, actor=args.actor, name=args.name)
    if args.command == "settings":
        if args.on and args.off:
            raise ValidationError("give --on or --off, not both")
        if args.on or args.off:
            return set_strict_actor(store, actor=args.actor, enabled=bool(args.on))
        return {"strict_actor": strict_actor_enabled(store)}
    return None
