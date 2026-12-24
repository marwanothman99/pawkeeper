"""Registry domain: owners, animals, staff and rooms.

Owners and animals are network-wide; staff have a home branch and
rooms belong to a branch, defaulting to the main branch so single-site
use is unchanged. Room names are unique per branch, not globally.

Functions take a ``Store`` plus plain values, validate, write inside one
transaction, audit the mutation, and return typed result dicts (see
``pawkeeper.results``) the CLI can render without further derivation.
"""

from __future__ import annotations

from pawkeeper.branches import branch_filter_id, resolve_branch
from pawkeeper.common import (
    audit_now,
    fetch_filtered,
    fetch_limited,
    fetch_results,
    mutating,
    result_getter,
)
from pawkeeper.common import insert_or_conflict as _insert
from pawkeeper.common import now_iso as _now
from pawkeeper.errors import InvalidStateError, ValidationError
from pawkeeper.results import (
    Animal,
    Owner,
    Room,
    StaffMember,
    animal_from_row,
    owner_from_row,
    room_from_row,
    staff_from_row,
)
from pawkeeper.store import Store
from pawkeeper.validation import (
    escape_like,
    optional_phone,
    optional_text,
    parse_past_date,
    require_choice,
    require_email,
    require_positive_id,
    require_text,
    require_weight_grams,
)

SEXES = ("female", "male", "unknown")
STAFF_ROLES = ("veterinarian", "nurse", "receptionist")
ROOM_KINDS = ("consult", "surgery", "imaging", "isolation")

_STAFF_SELECT = (
    "SELECT s.id, s.branch_id, b.code AS branch_code, s.full_name, s.role,"
    " s.email, s.active, s.created_at FROM staff s"
    " JOIN branches b ON b.id = s.branch_id"
)
_ROOM_SELECT = (
    "SELECT r.id, r.branch_id, b.code AS branch_code, r.name, r.kind, r.created_at"
    " FROM rooms r JOIN branches b ON b.id = r.branch_id"
)


@mutating
def create_owner(
    store: Store,
    *,
    actor: str,
    full_name: str,
    email: str,
    phone: str | None = None,
    address: str | None = None,
) -> Owner:
    name = require_text(full_name, field="full name")
    clean_email = require_email(email)
    clean_phone = optional_phone(phone)
    clean_address = optional_text(address, field="address")
    owner_id = _insert(
        store,
        "INSERT INTO owners (full_name, email, phone, address, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (name, clean_email, clean_phone, clean_address, _now()),
        conflict=f"an owner with email {clean_email} already exists",
    )
    audit_now(store, actor, "create", "owner", owner_id, clean_email)
    return get_owner(store, owner_id)


get_owner = result_getter(
    "SELECT id, full_name, email, phone, address, created_at FROM owners",
    "",
    "owner",
    owner_from_row,
)


def list_owners(store: Store, *, search: str | None = None, limit: int = 100) -> list[Owner]:
    pattern = f"%{escape_like(search.strip())}%" if search and search.strip() else None
    return fetch_limited(
        store,
        "SELECT id, full_name, email, phone, address, created_at FROM owners"
        " WHERE (? IS NULL OR full_name LIKE ? ESCAPE '\\' OR email LIKE ? ESCAPE '\\')"
        " ORDER BY full_name, id",
        (pattern, pattern, pattern),
        owner_from_row,
        limit,
    )


@mutating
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
) -> Animal:
    require_positive_id(owner_id, field="owner id")
    clean_name = require_text(name, field="animal name", max_length=80)
    clean_species = require_text(species, field="species", max_length=60).lower()
    clean_breed = optional_text(breed, field="breed", max_length=80)
    require_choice(sex, SEXES, field="sex")
    clean_birth = _validate_birth_date(birth_date)
    clean_chip = optional_text(microchip, field="microchip", max_length=32)
    require_weight_grams(weight_grams)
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
    audit_now(store, actor, "create", "animal", animal_id, clean_name)
    return get_animal(store, animal_id)


def _validate_birth_date(value: str | None) -> str | None:
    cleaned = optional_text(value, field="birth date", max_length=10)
    if cleaned is None:
        return None
    parsed = parse_past_date(cleaned, field="birth date")
    return parsed.isoformat()


_ANIMAL_SELECT = (
    "SELECT a.id, a.owner_id, o.full_name AS owner_name, a.name, a.species,"
    " a.breed, a.sex, a.neutered, a.birth_date, a.microchip, a.weight_grams,"
    " (d.id IS NOT NULL) AS deceased, d.died_at AS deceased_at,"
    " a.created_at FROM animals a JOIN owners o ON o.id = a.owner_id"
    " LEFT JOIN death_records d ON d.animal_id = a.id"
)

get_animal = result_getter(_ANIMAL_SELECT, "a", "animal", animal_from_row)


def require_living_animal(store: Store, animal_id: int, *, what: str) -> None:
    """Refuse new care for a deceased animal; the shared booking guard.

    Animals have no status column: the death record (any manner) is
    what marks one deceased, so this one check - beside the getter
    every booking creator already calls - is what ``deceased`` means
    everywhere.
    """
    row = store.connection.execute(
        "SELECT manner, died_at FROM death_records WHERE animal_id = ?", (animal_id,)
    ).fetchone()
    if row is not None:
        raise InvalidStateError(
            f"animal {animal_id} is deceased ({row[0]} death recorded {row[1]});"
            f" no new {what} can be booked for a deceased animal"
        )


def list_animals(store: Store, *, owner_id: int | None = None, limit: int = 100) -> list[Animal]:
    if owner_id is not None:
        require_positive_id(owner_id, field="owner id")
    return fetch_filtered(
        store,
        _ANIMAL_SELECT,
        {"owner_id": ("a.owner_id = :owner_id", owner_id)},
        order="a.name, a.id",
        convert=animal_from_row,
        limit=limit,
    )


@mutating
def create_staff(
    store: Store,
    *,
    actor: str,
    full_name: str,
    role: str,
    email: str,
    active: bool | None = None,
    branch: str | int | None = None,
) -> StaffMember:
    name = require_text(full_name, field="full name")
    require_choice(role, STAFF_ROLES, field="role")
    clean_email = require_email(email)
    home = resolve_branch(store, branch, require_active=True)
    staff_id = _insert(
        store,
        "INSERT INTO staff (branch_id, full_name, role, email, active, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (home["id"], name, role, clean_email, 0 if active is False else 1, _now()),
        conflict=f"a staff member with email {clean_email} already exists",
    )
    audit_now(store, actor, "create", "staff", staff_id, role)
    return get_staff(store, staff_id)


get_staff = result_getter(_STAFF_SELECT, "s", "staff member", staff_from_row, id_field="staff id")


def require_active_staff(store: Store, staff_id: int) -> StaffMember:
    """A staff member who can still act; shared by every recorder."""
    member = get_staff(store, staff_id)
    if not member["active"]:
        raise InvalidStateError(f"staff member {staff_id} is inactive")
    return member


def require_active_veterinarian(store: Store, staff_id: int) -> StaffMember:
    """The one veterinarian capability check, shared by every caller."""
    veterinarian = get_staff(store, staff_id)
    if veterinarian["role"] != "veterinarian":
        raise ValidationError(
            f"staff member {staff_id} is a {veterinarian['role']}, not a veterinarian"
        )
    if not veterinarian["active"]:
        raise InvalidStateError(f"veterinarian {staff_id} is inactive")
    return veterinarian


CLINICAL_ROLES = ("veterinarian", "nurse")


def require_clinical_staff(store: Store, staff_id: int, *, work: str) -> StaffMember:
    """An active veterinarian or nurse; the clinical-work guard."""
    member = require_active_staff(store, staff_id)
    if member["role"] not in CLINICAL_ROLES:
        raise ValidationError(
            f"staff member {staff_id} is a {member['role']};"
            f" {work} is veterinarian or nurse work"
        )
    return member


def list_staff(
    store: Store, *, role: str | None = None, branch: str | int | None = None
) -> list[StaffMember]:
    require_choice(role, STAFF_ROLES, field="role")
    branch_id = branch_filter_id(store, branch)
    return fetch_results(
        store,
        _STAFF_SELECT + " WHERE (? IS NULL OR s.role = ?) AND (? IS NULL OR s.branch_id = ?)"
        " ORDER BY s.full_name, s.id",
        (role, role, branch_id, branch_id),
        convert=staff_from_row,
    )


@mutating
def create_room(
    store: Store, *, actor: str, name: str, kind: str, branch: str | int | None = None
) -> Room:
    clean_name = require_text(name, field="room name", max_length=80)
    require_choice(kind, ROOM_KINDS, field="room kind")
    site = resolve_branch(store, branch, require_active=True)
    room_id = _insert(
        store,
        "INSERT INTO rooms (branch_id, name, kind, created_at) VALUES (?, ?, ?, ?)",
        (site["id"], clean_name, kind, _now()),
        conflict=f"branch {site['code']} already has a room named {clean_name}",
    )
    audit_now(store, actor, "create", "room", room_id, kind)
    return get_room(store, room_id)


get_room = result_getter(_ROOM_SELECT, "r", "room", room_from_row)


def list_rooms(store: Store, *, branch: str | int | None = None) -> list[Room]:
    branch_id = branch_filter_id(store, branch)
    return fetch_results(
        store,
        _ROOM_SELECT + " WHERE (? IS NULL OR r.branch_id = ?) ORDER BY b.code, r.name, r.id",
        (branch_id, branch_id),
        convert=room_from_row,
    )
