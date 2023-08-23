"""Boarding: kennels and stays with capacity and compatibility rules.

A kennel holds up to ``capacity`` animals at once, but never mixes
species in the same overlapping window, never takes an animal heavier
than its limit, and an isolation kennel holds exactly one animal
regardless of its nominal capacity. An animal cannot be in two places:
overlapping stays for the same animal conflict across all kennels.
Cancelled and checked-out stays free their space. Kennels belong to a
branch (names unique per branch); a stay's branch is its kennel's, and
animals are network-wide, so an animal can board at any site.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from vetora.branches import resolve_branch
from vetora.common import insert_or_conflict, now_iso, row_dict
from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from vetora.registry import get_animal
from vetora.store import Store
from vetora.validation import (
    format_instant,
    optional_text,
    parse_instant,
    require_actor,
    require_choice,
    require_positive_id,
    require_text,
    utc_midnight,
)

STAY_STATUSES = ("reserved", "checked_in", "checked_out", "cancelled")
BLOCKING_STATUSES = ("reserved", "checked_in")
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "reserved": ("checked_in", "cancelled"),
    "checked_in": ("checked_out",),
    "checked_out": (),
    "cancelled": (),
}
MAX_STAY_DAYS = 90

_STAY_SELECT = (
    "SELECT b.id, b.animal_id, a.name AS animal_name, a.species, a.owner_id,"
    " b.kennel_id, k.name AS kennel_name, k.branch_id, br.code AS branch_code,"
    " b.starts_at, b.ends_at, b.status,"
    " b.feeding_notes, b.medication_notes, b.checked_in_at, b.checked_out_at,"
    " b.created_at FROM boarding_stays b"
    " JOIN animals a ON a.id = b.animal_id JOIN kennels k ON k.id = b.kennel_id"
    " JOIN branches br ON br.id = k.branch_id"
)


def create_kennel(
    store: Store,
    *,
    actor: str,
    name: str,
    capacity: int,
    max_weight_grams: int | None = None,
    isolation: bool = False,
    branch: str | int | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    clean_name = require_text(name, field="kennel name", max_length=80)
    if capacity <= 0:
        raise ValidationError("capacity must be positive")
    if isolation and capacity != 1:
        raise ValidationError("an isolation kennel must have capacity 1")
    if max_weight_grams is not None and max_weight_grams <= 0:
        raise ValidationError("max weight must be a positive number of grams")
    with store.transaction():
        site = resolve_branch(store, branch, require_active=True)
        kennel_id = insert_or_conflict(
            store,
            "INSERT INTO kennels (branch_id, name, capacity, max_weight_grams,"
            " isolation, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (site["id"], clean_name, capacity, max_weight_grams, 1 if isolation else 0, now_iso()),
            conflict=f"branch {site['code']} already has a kennel named {clean_name}",
        )
        store.audit(actor, "create", "kennel", kennel_id, clean_name, now_iso())
    return get_kennel(store, kennel_id)


def get_kennel(store: Store, kennel_id: int) -> dict[str, Any]:
    require_positive_id(kennel_id, field="kennel id")
    row = store.connection.execute(
        "SELECT k.id, k.branch_id, b.code AS branch_code, k.name, k.capacity,"
        " k.max_weight_grams, k.isolation, k.created_at FROM kennels k"
        " JOIN branches b ON b.id = k.branch_id WHERE k.id = ?",
        (kennel_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"kennel {kennel_id} does not exist")
    result = row_dict(row)
    result["isolation"] = bool(result["isolation"])
    return result


def list_kennels(store: Store, *, branch: str | int | None = None) -> list[dict[str, Any]]:
    branch_id = resolve_branch(store, branch)["id"] if branch is not None else None
    rows = store.connection.execute(
        "SELECT k.id, k.branch_id, b.code AS branch_code, k.name, k.capacity,"
        " k.max_weight_grams, k.isolation, k.created_at FROM kennels k"
        " JOIN branches b ON b.id = k.branch_id"
        " WHERE (? IS NULL OR k.branch_id = ?) ORDER BY b.code, k.name, k.id",
        (branch_id, branch_id),
    ).fetchall()
    kennels = [row_dict(row) for row in rows]
    for kennel in kennels:
        kennel["isolation"] = bool(kennel["isolation"])
    return kennels


def reserve_stay(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    kennel_id: int,
    starts_at: str,
    ends_at: str,
    feeding_notes: str | None = None,
    medication_notes: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    start = parse_instant(starts_at, field="starts at")
    end = parse_instant(ends_at, field="ends at")
    if end <= start:
        raise ValidationError("ends at must be after starts at")
    if (end - start).days > MAX_STAY_DAYS:
        raise ValidationError(f"a stay must be at most {MAX_STAY_DAYS} days")
    clean_feeding = optional_text(feeding_notes, field="feeding notes", max_length=1000)
    clean_medication = optional_text(medication_notes, field="medication notes", max_length=1000)
    with store.transaction():
        animal = get_animal(store, animal_id)
        kennel = get_kennel(store, kennel_id)
        resolve_branch(store, int(kennel["branch_id"]), require_active=True)
        limit = kennel["max_weight_grams"]
        if limit is not None:
            if animal["weight_grams"] is None:
                raise ValidationError(
                    f"kennel {kennel['name']} has a weight limit but animal"
                    f" {animal_id} has no recorded weight"
                )
            if int(animal["weight_grams"]) > int(limit):
                raise ValidationError(
                    f"animal weighs {animal['weight_grams']}g, over kennel"
                    f" {kennel['name']} limit of {limit}g"
                )
        overlapping = store.connection.execute(
            "SELECT b.id, b.animal_id, b.kennel_id, a.species, b.starts_at, b.ends_at"
            " FROM boarding_stays b JOIN animals a ON a.id = b.animal_id"
            " WHERE b.status IN (SELECT value FROM json_each(?))"
            " AND b.starts_at < ? AND b.ends_at > ?"
            " AND (b.animal_id = ? OR b.kennel_id = ?) ORDER BY b.starts_at, b.id",
            (
                json.dumps(list(BLOCKING_STATUSES)),
                format_instant(end),
                format_instant(start),
                animal_id,
                kennel_id,
            ),
        ).fetchall()
        same_kennel = [row for row in overlapping if row["kennel_id"] == kennel_id]
        for row in overlapping:
            if row["animal_id"] == animal_id:
                raise ConflictError(
                    f"animal is already boarding in stay {row['id']}"
                    f" from {row['starts_at']} to {row['ends_at']}"
                )
        for row in same_kennel:
            if row["species"] != animal["species"]:
                raise ConflictError(
                    f"kennel {kennel['name']} already holds a {row['species']}"
                    " in that window; species are not mixed"
                )
        if len(same_kennel) >= int(kennel["capacity"]):
            raise ConflictError(
                f"kennel {kennel['name']} is full (capacity {kennel['capacity']})" " in that window"
            )
        cursor = store.connection.execute(
            "INSERT INTO boarding_stays (animal_id, kennel_id, starts_at, ends_at,"
            " feeding_notes, medication_notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                animal_id,
                kennel_id,
                format_instant(start),
                format_instant(end),
                clean_feeding,
                clean_medication,
                now_iso(),
            ),
        )
        stay_id = int(cursor.lastrowid or 0)
        store.audit(actor, "reserve", "boarding_stay", stay_id, str(kennel["name"]), now_iso())
    return get_stay(store, stay_id)


def get_stay(store: Store, stay_id: int) -> dict[str, Any]:
    require_positive_id(stay_id, field="stay id")
    row = store.connection.execute(_STAY_SELECT + " WHERE b.id = ?", (stay_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"boarding stay {stay_id} does not exist")
    return row_dict(row)


def list_stays(
    store: Store,
    *,
    kennel_id: int | None = None,
    status: str | None = None,
    overlapping_date: str | None = None,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    require_choice(status, STAY_STATUSES, field="status")
    if limit <= 0:
        raise ValidationError("limit must be positive")
    day_start = day_end = None
    if overlapping_date is not None:
        start = utc_midnight(overlapping_date)
        day_start = format_instant(start)
        day_end = format_instant(start + timedelta(days=1))
    branch_id = resolve_branch(store, branch)["id"] if branch is not None else None
    rows = store.connection.execute(
        _STAY_SELECT + " WHERE (? IS NULL OR b.kennel_id = ?)"
        " AND (? IS NULL OR b.status = ?)"
        " AND (? IS NULL OR k.branch_id = ?)"
        " AND (? IS NULL OR (b.starts_at < ? AND b.ends_at > ?))"
        " ORDER BY b.starts_at, b.id LIMIT ?",
        (
            kennel_id,
            kennel_id,
            status,
            status,
            branch_id,
            branch_id,
            day_start,
            day_end,
            day_start,
            limit,
        ),
    ).fetchall()
    return [row_dict(row) for row in rows]


def change_stay_status(
    store: Store, *, actor: str, stay_id: int, new_status: str, at: str | None = None
) -> dict[str, Any]:
    actor = require_actor(actor)
    require_choice(new_status, STAY_STATUSES, field="status")
    stamp = format_instant(parse_instant(at, field="at")) if at else now_iso()
    with store.transaction():
        stay = get_stay(store, stay_id)
        allowed = TRANSITIONS[str(stay["status"])]
        if new_status not in allowed:
            raise InvalidStateError(
                f"stay {stay_id} is {stay['status']} and cannot become {new_status}"
                + (f"; allowed: {', '.join(allowed)}" if allowed else "; it is final")
            )
        if new_status == "checked_in":
            store.connection.execute(
                "UPDATE boarding_stays SET status = ?, checked_in_at = ? WHERE id = ?",
                (new_status, stamp, stay_id),
            )
        elif new_status == "checked_out":
            if stay["checked_in_at"] and stamp < str(stay["checked_in_at"]):
                raise ValidationError("check-out must not be before check-in")
            store.connection.execute(
                "UPDATE boarding_stays SET status = ?, checked_out_at = ? WHERE id = ?",
                (new_status, stamp, stay_id),
            )
        else:
            store.connection.execute(
                "UPDATE boarding_stays SET status = ? WHERE id = ?", (new_status, stay_id)
            )
        store.audit(
            actor,
            "status",
            "boarding_stay",
            stay_id,
            f"{stay['status']} -> {new_status}",
            now_iso(),
        )
    return get_stay(store, stay_id)


def occupancy(
    store: Store, *, on_date: str, branch: str | int | None = None
) -> list[dict[str, Any]]:
    """Animals present per kennel on one UTC date, grouped in SQL."""
    start = utc_midnight(on_date)
    day_start = format_instant(start)
    day_end = format_instant(start + timedelta(days=1))
    branch_id = resolve_branch(store, branch)["id"] if branch is not None else None
    rows = store.connection.execute(
        "SELECT k.id AS kennel_id, k.name AS kennel_name, k.capacity,"
        " br.code AS branch_code, COUNT(b.id) AS animals_present"
        " FROM kennels k JOIN branches br ON br.id = k.branch_id"
        " LEFT JOIN boarding_stays b"
        "   ON b.kennel_id = k.id AND b.status IN ('reserved', 'checked_in')"
        "   AND b.starts_at < ? AND b.ends_at > ?"
        " WHERE (? IS NULL OR k.branch_id = ?)"
        " GROUP BY k.id, k.name, k.capacity, br.code ORDER BY br.code, k.name, k.id",
        (day_end, day_start, branch_id, branch_id),
    ).fetchall()
    return [row_dict(row) for row in rows]
