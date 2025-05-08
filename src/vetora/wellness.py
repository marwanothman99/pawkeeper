"""Screening protocols: species/life-stage checklists for wellness.

A protocol is reference data - one species (or ``any``) at one life
stage, repeated every ``interval_days`` - with checklist items the
wellness visit works through. Life stage derives from species and
birth date in whole days, so boundaries are exact and testable:

- dog: ``puppy`` under 365 days, ``adult`` to 7 years (2555 days),
  ``senior`` from 2555 days;
- cat: ``kitten`` under 365 days, ``adult`` to 10 years (3650
  days), ``senior`` from 3650 days;
- any other species: ``juvenile`` under 365 days (matching only an
  ``any`` protocol - a baby rabbit is not an adult), ``adult`` to
  7 years, ``senior`` from 2555 days.

An unknown birth date derives no stage at all: enrolment on a
life-stage-specific protocol refuses rather than guessing an age,
while an ``any``-stage protocol still enrols. ``puppy`` protocols
are for dogs and ``kitten`` protocols for cats, enforced when the
protocol is created so a mismatch cannot be stored.
Enrolments: ``wellness_enrolments``; checks: ``wellness_checks``.
"""

from __future__ import annotations

import re
from datetime import date

from vetora.common import (
    audit_now,
    audit_status,
    fetch_result,
    fetch_results,
    insert_or_conflict,
    now_iso,
)
from vetora.errors import InvalidStateError, ValidationError
from vetora.results_wellness import (
    ProtocolDetail,
    ProtocolItem,
    ScreeningProtocol,
    item_from_row,
    protocol_from_row,
)
from vetora.store import Store
from vetora.validation import (
    parse_date,
    require_actor,
    require_bounded_int,
    require_choice,
    require_limit,
    require_positive_id,
    require_text,
)

LIFE_STAGES = ("puppy", "kitten", "adult", "senior", "any")
ITEM_KINDS = (
    "exam",
    "blood",
    "urine",
    "faecal",
    "dental",
    "weight",
    "vaccination_review",
    "parasite",
)
YOUNG_DAYS = 365
DOG_SENIOR_DAYS = 7 * 365
CAT_SENIOR_DAYS = 10 * 365
_CODE = re.compile(r"^[A-Z0-9][A-Z0-9-]{0,31}$")

PROTOCOL_SELECT = (
    "SELECT id, code, name, species, life_stage, interval_days, active,"
    " created_by, created_at FROM screening_protocols"
)
ITEM_SELECT = (
    "SELECT id, protocol_id, kind, label, required, created_by, created_at" " FROM protocol_items"
)


def life_stage_for(species: str, birth_date: str | None, on: date) -> str | None:
    """The animal's life stage on ``on``; ``None`` when age is unknown."""
    if birth_date is None:
        return None
    born = parse_date(birth_date, field="birth date")
    age_days = (on - born).days
    if age_days < 0:
        raise ValidationError("date must not be before the animal's birth date")
    clean_species = species.strip().lower()
    if age_days < YOUNG_DAYS:
        return {"dog": "puppy", "cat": "kitten"}.get(clean_species, "juvenile")
    senior_days = CAT_SENIOR_DAYS if clean_species == "cat" else DOG_SENIOR_DAYS
    return "senior" if age_days >= senior_days else "adult"


def require_protocol_match(
    protocol: ScreeningProtocol, *, species: str, birth_date: str | None, on: date
) -> None:
    """Refuse enrolment when species or life stage does not match."""
    if protocol["species"] != "any" and protocol["species"] != species.strip().lower():
        raise ValidationError(
            f"protocol {protocol['code']} is for {protocol['species']},"
            f" not {species.strip().lower()}"
        )
    if protocol["life_stage"] == "any":
        return
    stage = life_stage_for(species, birth_date, on)
    if stage is None:
        raise ValidationError(
            f"protocol {protocol['code']} is for {protocol['life_stage']} animals"
            " but this animal's birth date is unknown, so its life stage"
            " cannot be derived"
        )
    if stage != protocol["life_stage"]:
        raise ValidationError(
            f"protocol {protocol['code']} is for {protocol['life_stage']} animals;"
            f" this animal is {stage} on {on.isoformat()}"
        )


def create_protocol(
    store: Store,
    *,
    actor: str,
    code: str,
    name: str,
    species: str,
    life_stage: str,
    interval_days: int,
    active: bool = True,
) -> ScreeningProtocol:
    actor = require_actor(actor)
    clean_code = require_text(code, field="protocol code", max_length=32).upper()
    if not _CODE.match(clean_code):
        raise ValidationError(
            "protocol code must be 1-32 letters, digits or hyphens,"
            " starting with a letter or digit"
        )
    clean_name = require_text(name, field="protocol name", max_length=200)
    clean_species = require_text(species, field="species", max_length=60).lower()
    require_choice(life_stage, LIFE_STAGES, field="life stage")
    if life_stage == "puppy" and clean_species != "dog":
        raise ValidationError("a puppy protocol is for dogs")
    if life_stage == "kitten" and clean_species != "cat":
        raise ValidationError("a kitten protocol is for cats")
    interval = require_bounded_int(interval_days, field="interval days", minimum=1, maximum=3650)
    if not isinstance(active, bool):
        raise ValidationError("active must be true or false")
    with store.transaction():
        protocol_id = insert_or_conflict(
            store,
            "INSERT INTO screening_protocols (code, name, species, life_stage,"
            " interval_days, active, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                clean_code,
                clean_name,
                clean_species,
                life_stage,
                interval,
                int(active),
                actor,
                now_iso(),
            ),
            conflict=f"a screening protocol with code {clean_code} already exists",
        )
        audit_now(store, actor, "create", "screening_protocol", protocol_id, clean_code)
    return get_protocol(store, protocol_id)


def get_protocol(store: Store, protocol_id: int) -> ScreeningProtocol:
    require_positive_id(protocol_id, field="screening protocol id")
    return fetch_result(
        store,
        PROTOCOL_SELECT + " WHERE id = ?",
        (protocol_id,),
        missing=f"screening protocol {protocol_id} does not exist",
        convert=protocol_from_row,
    )


def list_protocols(
    store: Store,
    *,
    species: str | None = None,
    life_stage: str | None = None,
    active_only: bool = False,
    limit: int = 200,
) -> list[ScreeningProtocol]:
    require_choice(life_stage, LIFE_STAGES, field="life stage", include_value=False)
    require_limit(limit)
    clean_species = species.strip().lower() if species else None
    return fetch_results(
        store,
        PROTOCOL_SELECT + " WHERE (:species IS NULL OR species = :species)"
        " AND (:stage IS NULL OR life_stage = :stage)"
        " AND (:active = 0 OR active = 1) ORDER BY code, id LIMIT :limit",
        {
            "species": clean_species,
            "stage": life_stage,
            "active": int(active_only),
            "limit": limit,
        },
        convert=protocol_from_row,
    )


def set_protocol_active(
    store: Store, *, actor: str, protocol_id: int, active: bool
) -> ScreeningProtocol:
    """Deactivate or reactivate a protocol; enrolments already open continue."""
    actor = require_actor(actor)
    with store.transaction():
        protocol = get_protocol(store, protocol_id)
        if protocol["active"] == active:
            state = "active" if active else "inactive"
            raise InvalidStateError(f"protocol {protocol['code']} is already {state}")
        store.connection.execute(
            "UPDATE screening_protocols SET active = ? WHERE id = ?",
            (int(active), protocol_id),
        )
        audit_status(
            store,
            actor=actor,
            entity="screening_protocol",
            entity_id=protocol_id,
            current="active" if protocol["active"] else "inactive",
            new_status="active" if active else "inactive",
        )
    return get_protocol(store, protocol_id)


def add_protocol_item(
    store: Store,
    *,
    actor: str,
    protocol_id: int,
    kind: str,
    label: str,
    required: bool = True,
) -> ProtocolItem:
    actor = require_actor(actor)
    require_choice(kind, ITEM_KINDS, field="item kind")
    clean_label = require_text(label, field="item label", max_length=200)
    if not isinstance(required, bool):
        raise ValidationError("required must be true or false")
    with store.transaction():
        protocol = get_protocol(store, protocol_id)
        item_id = insert_or_conflict(
            store,
            "INSERT INTO protocol_items (protocol_id, kind, label, required,"
            " created_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (protocol_id, kind, clean_label, int(required), actor, now_iso()),
            conflict=f"protocol {protocol['code']} already has a {kind} item"
            f" labelled {clean_label}",
        )
        audit_now(store, actor, "create", "protocol_item", item_id, clean_label)
    return get_protocol_item(store, item_id)


def get_protocol_item(store: Store, item_id: int) -> ProtocolItem:
    require_positive_id(item_id, field="protocol item id")
    return fetch_result(
        store,
        ITEM_SELECT + " WHERE id = ?",
        (item_id,),
        missing=f"protocol item {item_id} does not exist",
        convert=item_from_row,
    )


def list_protocol_items(store: Store, *, protocol_id: int) -> list[ProtocolItem]:
    get_protocol(store, protocol_id)
    return fetch_results(
        store,
        ITEM_SELECT + " WHERE protocol_id = ? ORDER BY id",
        (protocol_id,),
        convert=item_from_row,
    )


def protocol_detail(store: Store, *, protocol_id: int) -> ProtocolDetail:
    return {
        "protocol": get_protocol(store, protocol_id),
        "items": list_protocol_items(store, protocol_id=protocol_id),
    }
