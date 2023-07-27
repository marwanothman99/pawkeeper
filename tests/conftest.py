"""Shared fixtures: a fresh database per test, seeded via domain creators."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from vetora.registry import create_animal, create_owner, create_room, create_staff
from vetora.store import Store

ACTOR = "reception"
# Shared CLI argv for creating the fixture veterinarian.
STAFF_ADD = (
    "staff",
    "add",
    "--name",
    "Grace",
    "--role",
    "veterinarian",
    "--email",
    "grace@example.com",
)


@pytest.fixture()
def store(tmp_path: Path) -> Iterator[Store]:
    with Store(tmp_path / "vetora.db") as opened:
        yield opened


@pytest.fixture()
def clinic(store: Store) -> dict[str, int]:
    """One owner, animal, veterinarian, nurse and room, ready to book."""
    owner = create_owner(store, actor=ACTOR, full_name="Ada Lovelace", email="ada@example.com")
    animal = create_animal(
        store,
        actor=ACTOR,
        owner_id=owner["id"],
        name="Biscuit",
        species="dog",
        sex="female",
        neutered=True,
        weight_grams=8200,
    )
    vet = create_staff(
        store,
        actor=ACTOR,
        full_name="Grace Hopper",
        role="veterinarian",
        email="grace@example.com",
    )
    nurse = create_staff(
        store,
        actor=ACTOR,
        full_name="Alan Turing",
        role="nurse",
        email="alan@example.com",
    )
    room = create_room(store, actor=ACTOR, name="Consult 1", kind="consult")
    return {
        "owner_id": owner["id"],
        "animal_id": animal["id"],
        "veterinarian_id": vet["id"],
        "nurse_id": nurse["id"],
        "room_id": room["id"],
    }
