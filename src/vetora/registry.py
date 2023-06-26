"""Registry domain: owners, animals, staff and rooms.

Functions take a ``Store`` plus plain values, validate, write inside one
transaction, audit the mutation, and return plain dicts the CLI can render
without further derivation.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from vetora.common import insert_or_conflict as _insert
from vetora.common import now_iso as _now
from vetora.common import row_dict as _row
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.store import Store
from vetora.validation import (
    escape_like,
    optional_phone,
    optional_text,
    require_actor,
    require_email,
    require_positive_id,
    require_text,
)

SEXES = ("female", "male", "unknown")
STAFF_ROLES = ("veterinarian", "nurse", "receptionist")
ROOM_KINDS = ("consult", "surgery", "imaging", "isolation")


def create_owner(
    store: Store,
    *,
    actor: str,
    full_name: str,
    email: str,
    phone: str | None = None,
    address: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    name = require_text(full_name, field="full name")
    clean_email = require_email(email)
    clean_phone = optional_phone(phone)
    clean_address = optional_text(address, field="address")
    with store.transaction():
        owner_id = _insert(
            store,
            "INSERT INTO owners (full_name, email, phone, address, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (name, clean_email, clean_phone, clean_address, _now()),
            conflict=f"an owner with email {clean_email} already exists",
        )
        store.audit(actor, "create", "owner", owner_id, clean_email, _now())
    return get_owner(store, owner_id)


def get_owner(store: Store, owner_id: int) -> dict[str, Any]:
    require_positive_id(owner_id, field="owner id")
    row = store.connection.execute(
        "SELECT id, full_name, email, phone, address, created_at FROM owners WHERE id = ?",
        (owner_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"owner {owner_id} does not exist")
    return _row(row)


def list_owners(
    store: Store, *, search: str | None = None, limit: int = 100
) -> list[dict[str, Any]]:
    if limit <= 0:
        raise ValidationError("limit must be positive")
    pattern = f"%{escape_like(search.strip())}%" if search and search.strip() else None
    rows = store.connection.execute(
        "SELECT id, full_name, email, phone, address, created_at FROM owners"
        " WHERE (? IS NULL OR full_name LIKE ? ESCAPE '\\' OR email LIKE ? ESCAPE '\\')"
        " ORDER BY full_name, id LIMIT ?",
        (pattern, pattern, pattern, limit),
    ).fetchall()
    return [_row(row) for row in rows]


def create_animal(
    store: Store,
    *,
    actor: str,
    owner_id: int,
    name: str,
    species: str,
    breed: str | None = None,
    sex: str = "unknown",
    neutered: bool = False,
    birth_date: str | None = None,
    microchip: str | None = None,
    weight_grams: int | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    require_positive_id(owner_id, field="owner id")
    clean_name = require_text(name, field="animal name", max_length=80)
    clean_species = require_text(species, field="species", max_length=60).lower()
    clean_breed = optional_text(breed, field="breed", max_length=80)
    if sex not in SEXES:
        raise ValidationError(f"sex must be one of {', '.join(SEXES)}, got {sex!r}")
    clean_birth = _validate_birth_date(birth_date)
    clean_chip = optional_text(microchip, field="microchip", max_length=32)
    if weight_grams is not None and weight_grams <= 0:
        raise ValidationError("weight must be a positive number of grams")
    with store.transaction():
        get_owner(store, owner_id)
        animal_id = _insert(
            store,
            "INSERT INTO animals (owner_id, name, species, breed, sex, neutered,"
            " birth_date, microchip, weight_grams, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                owner_id,
                clean_name,
                clean_species,
                clean_breed,
                sex,
                1 if neutered else 0,
                clean_birth,
                clean_chip,
                weight_grams,
                _now(),
            ),
            conflict=f"microchip {clean_chip} is already registered",
        )
        store.audit(actor, "create", "animal", animal_id, clean_name, _now())
    return get_animal(store, animal_id)


def _validate_birth_date(value: str | None) -> str | None:
    cleaned = optional_text(value, field="birth date", max_length=10)
    if cleaned is None:
        return None
    try:
        parsed = date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValidationError(f"birth date is not an ISO date: {value!r}") from exc
    if parsed > datetime.now(timezone.utc).date():
        raise ValidationError("birth date must not be in the future")
    return parsed.isoformat()


def get_animal(store: Store, animal_id: int) -> dict[str, Any]:
    require_positive_id(animal_id, field="animal id")
    row = store.connection.execute(
        "SELECT a.id, a.owner_id, o.full_name AS owner_name, a.name, a.species, a.breed,"
        " a.sex, a.neutered, a.birth_date, a.microchip, a.weight_grams, a.created_at"
        " FROM animals a JOIN owners o ON o.id = a.owner_id WHERE a.id = ?",
        (animal_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"animal {animal_id} does not exist")
    result = _row(row)
    result["neutered"] = bool(result["neutered"])
    return result


def list_animals(
    store: Store, *, owner_id: int | None = None, limit: int = 100
) -> list[dict[str, Any]]:
    if limit <= 0:
        raise ValidationError("limit must be positive")
    if owner_id is not None:
        require_positive_id(owner_id, field="owner id")
    rows = store.connection.execute(
        "SELECT a.id, a.owner_id, o.full_name AS owner_name, a.name, a.species, a.breed,"
        " a.sex, a.neutered, a.birth_date, a.microchip, a.weight_grams, a.created_at"
        " FROM animals a JOIN owners o ON o.id = a.owner_id"
        " WHERE (? IS NULL OR a.owner_id = ?) ORDER BY a.name, a.id LIMIT ?",
        (owner_id, owner_id, limit),
    ).fetchall()
    animals = [_row(row) for row in rows]
    for animal in animals:
        animal["neutered"] = bool(animal["neutered"])
    return animals


def create_staff(
    store: Store,
    *,
    actor: str,
    full_name: str,
    role: str,
    email: str,
    active: bool | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    name = require_text(full_name, field="full name")
    if role not in STAFF_ROLES:
        raise ValidationError(f"role must be one of {', '.join(STAFF_ROLES)}, got {role!r}")
    clean_email = require_email(email)
    with store.transaction():
        staff_id = _insert(
            store,
            "INSERT INTO staff (full_name, role, email, active, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (name, role, clean_email, 0 if active is False else 1, _now()),
            conflict=f"a staff member with email {clean_email} already exists",
        )
        store.audit(actor, "create", "staff", staff_id, role, _now())
    return get_staff(store, staff_id)


def get_staff(store: Store, staff_id: int) -> dict[str, Any]:
    require_positive_id(staff_id, field="staff id")
    row = store.connection.execute(
        "SELECT id, full_name, role, email, active, created_at FROM staff WHERE id = ?",
        (staff_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"staff member {staff_id} does not exist")
    result = _row(row)
    result["active"] = bool(result["active"])
    return result


def require_active_veterinarian(store: Store, staff_id: int) -> dict[str, Any]:
    """The one veterinarian capability check, shared by every caller."""
    veterinarian = get_staff(store, staff_id)
    if veterinarian["role"] != "veterinarian":
        raise ValidationError(
            f"staff member {staff_id} is a {veterinarian['role']}, not a veterinarian"
        )
    if not veterinarian["active"]:
        raise InvalidStateError(f"veterinarian {staff_id} is inactive")
    return veterinarian


def list_staff(store: Store, *, role: str | None = None) -> list[dict[str, Any]]:
    if role is not None and role not in STAFF_ROLES:
        raise ValidationError(f"role must be one of {', '.join(STAFF_ROLES)}, got {role!r}")
    rows = store.connection.execute(
        "SELECT id, full_name, role, email, active, created_at FROM staff"
        " WHERE (? IS NULL OR role = ?) ORDER BY full_name, id",
        (role, role),
    ).fetchall()
    members = [_row(row) for row in rows]
    for member in members:
        member["active"] = bool(member["active"])
    return members


def create_room(store: Store, *, actor: str, name: str, kind: str) -> dict[str, Any]:
    actor = require_actor(actor)
    clean_name = require_text(name, field="room name", max_length=80)
    if kind not in ROOM_KINDS:
        raise ValidationError(f"room kind must be one of {', '.join(ROOM_KINDS)}, got {kind!r}")
    with store.transaction():
        room_id = _insert(
            store,
            "INSERT INTO rooms (name, kind, created_at) VALUES (?, ?, ?)",
            (clean_name, kind, _now()),
            conflict=f"a room named {clean_name} already exists",
        )
        store.audit(actor, "create", "room", room_id, kind, _now())
    return get_room(store, room_id)


def get_room(store: Store, room_id: int) -> dict[str, Any]:
    require_positive_id(room_id, field="room id")
    row = store.connection.execute(
        "SELECT id, name, kind, created_at FROM rooms WHERE id = ?", (room_id,)
    ).fetchone()
    if row is None:
        raise NotFoundError(f"room {room_id} does not exist")
    return _row(row)


def list_rooms(store: Store) -> list[dict[str, Any]]:
    rows = store.connection.execute(
        "SELECT id, name, kind, created_at FROM rooms ORDER BY name, id"
    ).fetchall()
    return [_row(row) for row in rows]
