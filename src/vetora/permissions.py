"""Registered actors, roles and strict-actor authorisation.

By default the actor name is attribution only (see SECURITY.md): any
non-blank name is accepted and audited. A clinic can register actors
with roles and switch on strict mode, after which the CLI refuses
mutations from unregistered or inactive actors and enforces the role
matrix below at the command boundary. This is authorisation for the
CLI surface, not authentication - anyone who can read the database
file can bypass it, and the docs say so.
"""

from __future__ import annotations

from typing import Any

from vetora.common import insert_or_conflict, now_iso, row_dict
from vetora.errors import InvalidStateError, NotFoundError, PermissionDeniedError
from vetora.registry import get_staff
from vetora.store import Store
from vetora.validation import require_actor, require_choice, require_text

ACTOR_ROLES = ("admin", "manager", "receptionist", "veterinarian", "nurse", "cashier")
STRICT_KEY = "strict_actor"

# Sensitive (command, action) pairs and the roles allowed to run them in
# strict mode. Anything not listed needs any registered active actor;
# admin can run everything. Reads are never role-restricted.
_RESTRICTED: dict[tuple[str, str], tuple[str, ...]] = {
    ("actor", "add"): ("admin",),
    ("actor", "deactivate"): ("admin",),
    ("settings", "strict-actor"): ("admin",),
    ("branch", "add"): ("manager",),
    ("branch", "deactivate"): ("manager",),
    ("branch", "activate"): ("manager",),
    ("rota", "publish"): ("manager",),
    ("rota", "enforcement"): ("manager",),
    ("rota", "swap-approve"): ("manager",),
    ("rota", "swap-reject"): ("manager",),
    ("staff", "add"): ("manager",),
    ("room", "add"): ("manager",),
    ("price", "add"): ("manager",),
    ("price", "deactivate"): ("manager",),
    ("invoice", "issue"): ("manager",),
    ("invoice", "credit"): ("manager",),
    ("invoice", "void"): ("manager",),
    ("invoice", "pay"): ("cashier", "manager"),
    ("invoice", "refund"): ("cashier", "manager"),
    ("medicine", "receive"): ("veterinarian", "nurse", "manager"),
    ("medicine", "dispense"): ("veterinarian", "nurse"),
    ("medicine", "adjust"): ("veterinarian", "nurse", "manager"),
    ("medicine", "transfer"): ("veterinarian", "nurse", "manager"),
    ("stock-count", "complete"): ("veterinarian", "nurse", "manager"),
    ("export", ""): ("manager",),
    ("snapshot", ""): ("manager",),
    ("import", ""): ("manager",),
    ("backup", ""): ("manager",),
    ("restore", ""): ("admin",),
}

_READ_ACTIONS = {
    "list",
    "show",
    "due",
    "summary",
    "occupancy",
    "register",
    "history",
    "batches",
    "expiring",
    "lines",
    "revenue",
    "utilisation",
    "clinical",
    "balances",
    "vaccinations",
    "weeks",
    "coverage",
    "hours",
    "swaps",
    "swap-show",
}


def create_actor(
    store: Store,
    *,
    actor: str,
    name: str,
    role: str,
    staff_id: int | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    clean_name = require_text(name, field="actor name", max_length=80)
    require_choice(role, ACTOR_ROLES, field="role")
    with store.transaction():
        if staff_id is not None:
            get_staff(store, staff_id)
        actor_id = insert_or_conflict(
            store,
            "INSERT INTO actors (name, role, staff_id, active, created_at)"
            " VALUES (?, ?, ?, 1, ?)",
            (clean_name, role, staff_id, now_iso()),
            conflict=f"actor {clean_name} already exists",
        )
        store.audit(actor, "create", "actor", actor_id, role, now_iso())
    return get_actor(store, clean_name)


def get_actor(store: Store, name: str) -> dict[str, Any]:
    clean_name = require_text(name, field="actor name", max_length=80)
    row = store.connection.execute(
        "SELECT id, name, role, staff_id, active, created_at FROM actors WHERE name = ?",
        (clean_name,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"actor {clean_name} is not registered")
    result = row_dict(row)
    result["active"] = bool(result["active"])
    return result


def list_actors(store: Store) -> list[dict[str, Any]]:
    rows = store.connection.execute(
        "SELECT id, name, role, staff_id, active, created_at FROM actors ORDER BY name"
    ).fetchall()
    actors = []
    for row in rows:
        item = row_dict(row)
        item["active"] = bool(item["active"])
        actors.append(item)
    return actors


def deactivate_actor(store: Store, *, actor: str, name: str) -> dict[str, Any]:
    actor = require_actor(actor)
    with store.transaction():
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
        store.audit(actor, "deactivate", "actor", int(registered["id"]), "", now_iso())
    return get_actor(store, name)


def strict_actor_enabled(store: Store) -> bool:
    row = store.connection.execute(
        "SELECT value FROM clinic_settings WHERE key = ?", (STRICT_KEY,)
    ).fetchone()
    return row is not None and str(row[0]) == "on"


def set_strict_actor(store: Store, *, actor: str, enabled: bool) -> dict[str, Any]:
    actor = require_actor(actor)
    with store.transaction():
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
        store.audit(
            actor,
            "strict_actor",
            "clinic_settings",
            0,
            "on" if enabled else "off",
            now_iso(),
        )
    return {"strict_actor": enabled}


def authorize(store: Store, *, actor: str, command: str, action: str | None) -> None:
    """Enforce strict mode for one CLI command; a no-op when it is off.

    Bootstrap: while no actor is registered, ``actor add`` is allowed so
    the first admin can be created. Enabling strict mode itself requires
    an admin to exist, and in strict mode only an admin can change it.
    """
    if command in ("init", "health"):
        return
    verb = action or ""
    if verb in _READ_ACTIONS or command in ("report", "audit"):
        return
    registered_count = int(store.connection.execute("SELECT COUNT(*) FROM actors").fetchone()[0])
    if command == "actor" and verb == "add" and registered_count == 0:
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
    allowed = _RESTRICTED.get((command, verb)) or _RESTRICTED.get((command, ""))
    if allowed is not None and registered["role"] not in (*allowed, "admin"):
        raise PermissionDeniedError(
            f"strict mode: role {registered['role']} cannot run"
            f" '{(command + ' ' + verb).strip()}'; needs {' or '.join(allowed)}"
        )
