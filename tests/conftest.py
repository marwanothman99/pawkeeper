"""Shared fixtures: a fresh database per test, seeded via domain creators."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from vetora.clinical import open_visit
from vetora.registry import create_animal, create_owner, create_room, create_staff
from vetora.scheduling import book_appointment
from vetora.store import Store
from vetora.surgery_procedures import create_procedure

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


def book_clinic_appointment(
    store: Store,
    clinic: dict[str, int],
    *,
    starts_at: str = "2026-01-05T10:00:00Z",
    duration_minutes: int = 30,
    reason: str = "limp",
) -> dict[str, object]:
    """The fixture clinic's standard booking, shared across test modules."""
    return book_appointment(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=clinic["veterinarian_id"],
        room_id=clinic["room_id"],
        starts_at=starts_at,
        duration_minutes=duration_minutes,
        reason=reason,
    )


def open_clinic_visit(
    store: Store,
    clinic: dict[str, int],
    appointment_id: int,
    *,
    started_at: str = "2026-01-05T10:05:00Z",
    complaint: str = "limp",
) -> dict[str, object]:
    return open_visit(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=clinic["veterinarian_id"],
        started_at=started_at,
        presenting_complaint=complaint,
        appointment_id=appointment_id,
    )


@pytest.fixture()
def theatre(store: Store, clinic: dict[str, int]) -> dict[str, int]:
    """The clinic plus a surgery theatre, second surgeon and a procedure."""
    room = create_room(store, actor=ACTOR, name="Theatre 1", kind="surgery")
    surgeon2 = create_staff(
        store,
        actor=ACTOR,
        full_name="Edsger Dijkstra",
        role="veterinarian",
        email="edsger@example.com",
    )
    create_procedure(store, actor=ACTOR, code="SPAY", name="Spay", typical_duration_minutes=60)
    return {**clinic, "theatre_id": room["id"], "surgeon2_id": surgeon2["id"]}
