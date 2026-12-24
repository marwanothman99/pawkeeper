import pytest

from pawkeeper.errors import ConflictError, NotFoundError, ValidationError
from pawkeeper.registry import (
    create_animal,
    create_owner,
    create_room,
    create_staff,
    get_animal,
    list_animals,
    list_owners,
)
from pawkeeper.store import Store

ACTOR = "reception"


def test_owner_round_trip_and_search(store: Store) -> None:
    owner = create_owner(store, actor=ACTOR, full_name="Ada Lovelace", email="ADA@example.com")
    assert owner["email"] == "ada@example.com"
    assert [row["id"] for row in list_owners(store, search="lovelace")] == [owner["id"]]
    assert [row["id"] for row in list_owners(store, search="Ada")] == [owner["id"]]
    assert [row["id"] for row in list_owners(store, search="%")] == []


def test_duplicate_owner_email_conflicts(store: Store) -> None:
    create_owner(store, actor=ACTOR, full_name="Ada", email="ada@example.com")
    with pytest.raises(ConflictError):
        create_owner(store, actor=ACTOR, full_name="Ada Again", email="ada@example.com")


def test_blank_actor_is_refused(store: Store) -> None:
    with pytest.raises(ValidationError, match="actor"):
        create_owner(store, actor="  ", full_name="Ada", email="ada@example.com")


def test_animal_requires_existing_owner(store: Store) -> None:
    with pytest.raises(NotFoundError):
        create_animal(store, actor=ACTOR, owner_id=99, name="Ghost", species="cat")


def test_animal_validation_and_listing(store: Store, clinic: dict[str, int]) -> None:
    animal = get_animal(store, clinic["animal_id"])
    assert animal["name"] == "Biscuit"
    assert animal["neutered"] is True
    assert animal["owner_name"] == "Ada Lovelace"
    assert [row["id"] for row in list_animals(store, owner_id=clinic["owner_id"])] == [
        clinic["animal_id"]
    ]
    with pytest.raises(ValidationError):
        create_animal(
            store,
            actor=ACTOR,
            owner_id=clinic["owner_id"],
            name="Future",
            species="cat",
            birth_date="2999-01-01",
        )
    with pytest.raises(ValidationError):
        create_animal(
            store,
            actor=ACTOR,
            owner_id=clinic["owner_id"],
            name="Heavy",
            species="cat",
            weight_grams=0,
        )


def test_microchip_is_unique(store: Store, clinic: dict[str, int]) -> None:
    create_animal(
        store,
        actor=ACTOR,
        owner_id=clinic["owner_id"],
        name="One",
        species="cat",
        microchip="985112003456789",
    )
    with pytest.raises(ConflictError):
        create_animal(
            store,
            actor=ACTOR,
            owner_id=clinic["owner_id"],
            name="Two",
            species="cat",
            microchip="985112003456789",
        )


def test_staff_and_room_uniqueness(store: Store) -> None:
    create_staff(store, actor=ACTOR, full_name="Grace", role="veterinarian", email="g@example.com")
    with pytest.raises(ConflictError):
        create_staff(store, actor=ACTOR, full_name="Grace 2", role="nurse", email="g@example.com")
    with pytest.raises(ValidationError):
        create_staff(store, actor=ACTOR, full_name="X", role="surgeon", email="x@example.com")
    create_room(store, actor=ACTOR, name="Consult 1", kind="consult")
    with pytest.raises(ConflictError):
        create_room(store, actor=ACTOR, name="Consult 1", kind="surgery")


def test_every_mutation_is_audited(store: Store, clinic: dict[str, int]) -> None:
    rows = store.connection.execute(
        "SELECT actor, action, entity FROM audit_log ORDER BY id"
    ).fetchall()
    assert [(row["action"], row["entity"]) for row in rows] == [
        ("create", "owner"),
        ("create", "animal"),
        ("create", "staff"),
        ("create", "staff"),
        ("create", "room"),
    ]
    assert {row["actor"] for row in rows} == {ACTOR}
