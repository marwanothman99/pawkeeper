"""CLI surface for registered actors and strict-actor settings."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_dispatch import Spec, dispatch_table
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


def _strict_actor(store: Store, *, actor: str, on: bool, off: bool) -> dict[str, Any]:
    """Show or set strict mode; the flag pair is CLI input, not domain."""
    if on and off:
        raise ValidationError("give --on or --off, not both")
    if on or off:
        return set_strict_actor(store, actor=actor, enabled=bool(on))
    return {"strict_actor": strict_actor_enabled(store)}


_SPECS: dict[tuple[str, str], Spec] = {
    ("actor", "add"): (create_actor, ("name", "role", "staff_id"), True),
    ("actor", "list"): (list_actors, (), False),
    ("actor", "deactivate"): (deactivate_actor, ("name",), True),
    ("settings", "strict-actor"): (_strict_actor, ("on", "off"), True),
}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    return dispatch_table(store, args, _SPECS)
