"""Registered actors, roles and strict-actor authorisation.

By default the actor name is attribution only (see SECURITY.md): any
non-blank name is accepted and audited. A clinic can register actors
with roles and switch on strict mode, after which the CLI refuses
mutations from unregistered or inactive actors and enforces the role
matrix (``permissions_mutations`` / ``permissions_reads``) at the
command boundary. This is authorisation for the
CLI surface, not authentication - anyone who can read the database
file can bypass it, and the docs say so.
"""

from __future__ import annotations

from typing import TypedDict

from vetora.common import (
    audit_now,
    fetch_result,
    fetch_results,
    insert_or_conflict,
    mutation,
    now_iso,
    row_converter,
)
from vetora.errors import InvalidStateError, NotFoundError, PermissionDeniedError
from vetora.permissions_mutations import ANY_ACTOR, RESTRICTED
from vetora.permissions_reads import READS
from vetora.registry import get_staff
from vetora.store import Store
from vetora.validation import require_choice, require_text

ACTOR_ROLES = ("admin", "manager", "receptionist", "veterinarian", "nurse", "cashier")
STRICT_KEY = "strict_actor"


class Actor(TypedDict):
    id: int
    name: str
    role: str
    staff_id: int | None
    active: bool
    created_at: str


class StrictActorSetting(TypedDict):
    strict_actor: bool


_actor_from_row = row_converter(Actor, "active")
_ACTOR_SELECT = "SELECT id, name, role, staff_id, active, created_at FROM actors"


def classified_commands() -> frozenset[tuple[str, str]]:
    """Every (command, action) pair authorisation knows how to judge."""
    return READS | ANY_ACTOR | frozenset(RESTRICTED)


def create_actor(
    store: Store,
    *,
    actor: str,
    name: str,
    role: str,
    staff_id: int | None = None,
) -> Actor:
    with mutation(store, actor) as actor:
        clean_name = require_text(name, field="actor name", max_length=80)
        require_choice(role, ACTOR_ROLES, field="role")
        if staff_id is not None:
            get_staff(store, staff_id)
        actor_id = insert_or_conflict(
            store,
            "INSERT INTO actors (name, role, staff_id, active, created_at)"
            " VALUES (?, ?, ?, 1, ?)",
            (clean_name, role, staff_id, now_iso()),
            conflict=f"actor {clean_name} already exists",
        )
        audit_now(store, actor, "create", "actor", actor_id, role)
    return get_actor(store, clean_name)


def get_actor(store: Store, name: str) -> Actor:
    clean_name = require_text(name, field="actor name", max_length=80)
    return fetch_result(
        store,
        _ACTOR_SELECT + " WHERE name = ?",
        (clean_name,),
        missing=f"actor {clean_name} is not registered",
        convert=_actor_from_row,
    )


def list_actors(store: Store) -> list[Actor]:
    return fetch_results(store, _ACTOR_SELECT + " ORDER BY name", (), convert=_actor_from_row)


def deactivate_actor(store: Store, *, actor: str, name: str) -> Actor:
    with mutation(store, actor) as actor:
        registered = get_actor(store, name)
        if not registered["active"]:
            raise InvalidStateError(f"actor {name} is already inactive")
        if registered["role"] == "admin" and strict_actor_enabled(store):
            admins = store.connection.execute(
                "SELECT COUNT(*) FROM actors WHERE role = 'admin' AND active = 1"
            ).fetchone()[0]
            if int(admins) <= 1:
                raise InvalidStateError(
                    "cannot deactivate the last active admin while strict mode is on"
                )
        store.connection.execute("UPDATE actors SET active = 0 WHERE id = ?", (registered["id"],))
        audit_now(store, actor, "deactivate", "actor", registered["id"], "")
    return get_actor(store, name)


def strict_actor_enabled(store: Store) -> bool:
    row = store.connection.execute(
        "SELECT value FROM clinic_settings WHERE key = ?", (STRICT_KEY,)
    ).fetchone()
    return row is not None and str(row[0]) == "on"


def set_strict_actor(store: Store, *, actor: str, enabled: bool) -> StrictActorSetting:
    with mutation(store, actor) as actor:
        if enabled:
            admins = store.connection.execute(
                "SELECT COUNT(*) FROM actors WHERE role = 'admin' AND active = 1"
            ).fetchone()[0]
            if int(admins) == 0:
                raise InvalidStateError(
                    "register an active admin actor before enabling strict mode"
                )
        store.connection.execute(
            "INSERT INTO clinic_settings (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (STRICT_KEY, "on" if enabled else "off"),
        )
        audit_now(store, actor, "strict_actor", "clinic_settings", 0, "on" if enabled else "off")
    return {"strict_actor": enabled}


def authorize(store: Store, *, actor: str, command: str, action: str | None) -> None:
    """Enforce strict mode for one CLI command; a no-op when it is off.

    Bootstrap: while no actor is registered, ``actor add`` is allowed so
    the first admin can be created. Enabling strict mode itself requires
    an admin to exist, and in strict mode only an admin can change it.
    An unclassified (command, action) pair is refused in every mode:
    classification is part of adding a command, not an afterthought.
    """
    verb = action or ""
    pair = (command, verb)
    if pair in READS:
        return
    if pair not in ANY_ACTOR and pair not in RESTRICTED:
        raise PermissionDeniedError(
            f"unclassified command {(command + ' ' + verb).strip()!r} refused (fail-closed)"
        )
    registered_count = int(store.connection.execute("SELECT COUNT(*) FROM actors").fetchone()[0])
    if pair == ("actor", "add") and registered_count == 0:
        return
    if not strict_actor_enabled(store):
        return
    if not actor.strip():
        raise PermissionDeniedError("strict mode: mutations require a registered --actor")
    try:
        registered = get_actor(store, actor)
    except NotFoundError as exc:
        raise PermissionDeniedError(f"strict mode: actor {actor!r} is not registered") from exc
    if not registered["active"]:
        raise PermissionDeniedError(f"strict mode: actor {actor!r} is inactive")
    allowed = RESTRICTED.get(pair)
    if allowed is not None and registered["role"] not in (*allowed, "admin"):
        raise PermissionDeniedError(
            f"strict mode: role {registered['role']} cannot run"
            f" '{(command + ' ' + verb).strip()}'; needs {' or '.join(allowed)}"
        )
