"""Branches: the sites of a veterinary practice network.

A branch is a physical site with a short unique code. Rooms, kennels,
stock batches and stock counts belong to exactly one branch, and every
staff member has a home branch; owners and animals are network-wide,
so an animal registered at one site can be seen at another without
re-registering. Migration 15 seeds one main branch and backfills
everything that predates branches onto it, and commands that name no
branch mean the main branch, so a single-site practice sees no change.

The cross-branch rule is deliberately strict: an appointment's room
must be at the veterinarian's home branch. There is no visiting-vet
exception; a veterinarian who works at two sites is modelled by moving
their home branch, and the refusal says so. That keeps "where did this
happen" answerable from the room alone.

A branch is ``active`` or ``inactive``. Deactivation refuses while
future appointments or active boarding stays still depend on the site,
and the main branch cannot be deactivated at all, because it is the
default every branch-less command resolves to. Reactivation is always
allowed. The timezone is recorded for display and planning; instants
are still stored and compared in UTC everywhere.
"""

from __future__ import annotations

import re
from typing import Any

from vetora.common import insert_or_conflict, now_iso, row_dict
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.store import Store
from vetora.validation import optional_text, require_actor, require_choice, require_text

BRANCH_STATUSES = ("active", "inactive")
MAIN_BRANCH_CODE = "MAIN"

_CODE = re.compile(r"^[A-Z0-9][A-Z0-9-]{0,15}$")
# IANA names are validated by shape only: resolving them needs a tz
# database the stdlib does not bundle on every platform, and nothing
# converts with this value yet, so a shape check is the honest guard.
_TIMEZONE = re.compile(r"^(UTC|[A-Za-z_]+(/[A-Za-z0-9_+-]+)+)$")

_SELECT = (
    "SELECT id, code, name, address, timezone, status, is_main,"
    " created_at, deactivated_at FROM branches"
)


def _branch_row(row: Any) -> dict[str, Any]:
    branch = row_dict(row)
    branch["is_main"] = bool(branch["is_main"])
    return branch


def _clean_code(code: str) -> str:
    cleaned = require_text(code, field="branch code", max_length=16).upper()
    if not _CODE.match(cleaned):
        raise ValidationError(
            "branch code must be 1-16 letters, digits or hyphens, starting"
            f" with a letter or digit, got {code!r}"
        )
    return cleaned


def create_branch(
    store: Store,
    *,
    actor: str,
    code: str,
    name: str,
    address: str | None = None,
    timezone: str = "UTC",
    status: str = "active",
) -> dict[str, Any]:
    actor = require_actor(actor)
    clean_code = _clean_code(code)
    clean_name = require_text(name, field="branch name", max_length=120)
    clean_address = optional_text(address, field="address", max_length=300)
    clean_timezone = require_text(timezone, field="timezone", max_length=64)
    if not _TIMEZONE.match(clean_timezone):
        raise ValidationError(
            f"timezone must be an IANA name such as Europe/London or UTC, got {timezone!r}"
        )
    require_choice(status, BRANCH_STATUSES, field="status")
    with store.transaction():
        branch_id = insert_or_conflict(
            store,
            "INSERT INTO branches (code, name, address, timezone, status, is_main,"
            " created_at, deactivated_at) VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
            (
                clean_code,
                clean_name,
                clean_address,
                clean_timezone,
                status,
                now_iso(),
                now_iso() if status == "inactive" else None,
            ),
            conflict=f"a branch with code {clean_code} already exists",
        )
        store.audit(actor, "create", "branch", branch_id, clean_code, now_iso())
    return get_branch(store, branch_id)


def get_branch(store: Store, branch_id: int) -> dict[str, Any]:
    if isinstance(branch_id, bool) or branch_id <= 0:
        raise ValidationError(f"branch id must be a positive id, got {branch_id}")
    row = store.connection.execute(_SELECT + " WHERE id = ?", (branch_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"branch {branch_id} does not exist")
    return _branch_row(row)


def get_branch_by_code(store: Store, code: str) -> dict[str, Any]:
    clean_code = _clean_code(code)
    row = store.connection.execute(_SELECT + " WHERE code = ?", (clean_code,)).fetchone()
    if row is None:
        raise NotFoundError(f"branch {clean_code} does not exist")
    return _branch_row(row)


def main_branch(store: Store) -> dict[str, Any]:
    row = store.connection.execute(_SELECT + " WHERE is_main = 1").fetchone()
    if row is None:  # pragma: no cover - migration 15 seeds exactly one
        raise NotFoundError("no main branch is configured")
    return _branch_row(row)


def resolve_branch(
    store: Store, ref: str | int | None, *, require_active: bool = False
) -> dict[str, Any]:
    """The one branch lookup: ``None`` means main, an int is an id, a
    string is a code. ``require_active`` refuses an inactive site for
    work that would create new obligations there."""
    if ref is None:
        branch = main_branch(store)
    elif isinstance(ref, int):
        branch = get_branch(store, ref)
    else:
        branch = get_branch_by_code(store, ref)
    if require_active and branch["status"] != "active":
        raise InvalidStateError(f"branch {branch['code']} is inactive")
    return branch


def list_branches(store: Store, *, status: str | None = None) -> list[dict[str, Any]]:
    require_choice(status, BRANCH_STATUSES, field="status")
    rows = store.connection.execute(
        _SELECT + " WHERE (? IS NULL OR status = ?) ORDER BY is_main DESC, code, id",
        (status, status),
    ).fetchall()
    return [_branch_row(row) for row in rows]


def _blocking_work(store: Store, branch_id: int) -> list[str]:
    """Future obligations that make deactivation a lie, counted in SQL."""
    now = now_iso()
    counts = store.connection.execute(
        "SELECT"
        " (SELECT COUNT(*) FROM appointments ap JOIN rooms r ON r.id = ap.room_id"
        "   WHERE r.branch_id = ? AND ap.status IN ('booked', 'checked_in')"
        "   AND ap.ends_at > ?) AS appointments,"
        " (SELECT COUNT(*) FROM boarding_stays b JOIN kennels k ON k.id = b.kennel_id"
        "   WHERE k.branch_id = ? AND b.status IN ('reserved', 'checked_in')"
        "   AND b.ends_at > ?) AS stays,"
        " (SELECT COUNT(*) FROM stock_counts"
        "   WHERE branch_id = ? AND status = 'open') AS open_counts",
        (branch_id, now, branch_id, now, branch_id),
    ).fetchone()
    blockers = []
    if int(counts["appointments"]):
        blockers.append(f"{counts['appointments']} future appointment(s)")
    if int(counts["stays"]):
        blockers.append(f"{counts['stays']} active boarding stay(s)")
    if int(counts["open_counts"]):
        blockers.append(f"{counts['open_counts']} open stock count(s)")
    return blockers


def deactivate_branch(store: Store, *, actor: str, ref: str | int) -> dict[str, Any]:
    actor = require_actor(actor)
    with store.transaction():
        branch = resolve_branch(store, ref)
        if branch["is_main"]:
            raise InvalidStateError(
                "the main branch cannot be deactivated; it is the default"
                " branch for commands that name none"
            )
        if branch["status"] == "inactive":
            raise InvalidStateError(f"branch {branch['code']} is already inactive")
        blockers = _blocking_work(store, int(branch["id"]))
        if blockers:
            raise InvalidStateError(
                f"branch {branch['code']} still has {' and '.join(blockers)};"
                " finish or cancel them before deactivating"
            )
        store.connection.execute(
            "UPDATE branches SET status = 'inactive', deactivated_at = ? WHERE id = ?",
            (now_iso(), branch["id"]),
        )
        store.audit(
            actor, "deactivate", "branch", int(branch["id"]), str(branch["code"]), now_iso()
        )
    return get_branch(store, int(branch["id"]))


def activate_branch(store: Store, *, actor: str, ref: str | int) -> dict[str, Any]:
    actor = require_actor(actor)
    with store.transaction():
        branch = resolve_branch(store, ref)
        if branch["status"] == "active":
            raise InvalidStateError(f"branch {branch['code']} is already active")
        store.connection.execute(
            "UPDATE branches SET status = 'active', deactivated_at = NULL WHERE id = ?",
            (branch["id"],),
        )
        store.audit(actor, "activate", "branch", int(branch["id"]), str(branch["code"]), now_iso())
    return get_branch(store, int(branch["id"]))
