import pytest

from pawkeeper.boarding import (
    change_stay_status,
    create_kennel,
    list_stays,
    reserve_stay,
)
from pawkeeper.errors import ConflictError, InvalidStateError, ValidationError
from pawkeeper.registry import create_animal, create_owner
from pawkeeper.reporting_daily import occupancy
from pawkeeper.store import Store
from tests.conftest import ACTOR

WINDOW = {"starts_at": "2026-02-01T09:00:00Z", "ends_at": "2026-02-04T09:00:00Z"}


def second_dog(store: Store, clinic: dict[str, int], name: str = "Pepper") -> int:
    animal = create_animal(
        store,
        actor=ACTOR,
        owner_id=clinic["owner_id"],
        name=name,
        species="dog",
        weight_grams=6000,
    )
    return int(animal["id"])


def test_capacity_species_and_animal_conflicts(store: Store, clinic: dict[str, int]) -> None:
    kennel = create_kennel(store, actor=ACTOR, name="Ward A", capacity=2)
    stay = reserve_stay(
        store, actor=ACTOR, animal_id=clinic["animal_id"], kennel_id=int(kennel["id"]), **WINDOW
    )
    assert stay["status"] == "reserved"
    with pytest.raises(ConflictError, match="already boarding"):
        reserve_stay(
            store, actor=ACTOR, animal_id=clinic["animal_id"], kennel_id=int(kennel["id"]), **WINDOW
        )
    dog2 = second_dog(store, clinic)
    reserve_stay(store, actor=ACTOR, animal_id=dog2, kennel_id=int(kennel["id"]), **WINDOW)
    dog3 = second_dog(store, clinic, "Mochi")
    with pytest.raises(ConflictError, match="full"):
        reserve_stay(store, actor=ACTOR, animal_id=dog3, kennel_id=int(kennel["id"]), **WINDOW)
    cat_owner = create_owner(store, actor=ACTOR, full_name="Bo", email="bo@example.com")
    cat = create_animal(
        store,
        actor=ACTOR,
        owner_id=int(cat_owner["id"]),
        name="Suki",
        species="cat",
        weight_grams=4000,
    )
    with pytest.raises(ConflictError, match="not mixed"):
        reserve_stay(
            store, actor=ACTOR, animal_id=int(cat["id"]), kennel_id=int(kennel["id"]), **WINDOW
        )
    # Cancelling frees capacity.
    change_stay_status(store, actor=ACTOR, stay_id=int(stay["id"]), new_status="cancelled")
    reserve_stay(store, actor=ACTOR, animal_id=dog3, kennel_id=int(kennel["id"]), **WINDOW)
    present = occupancy(store, on_date="2026-02-02")
    assert present[0]["animals_present"] == 2
    assert occupancy(store, on_date="2026-02-10")[0]["animals_present"] == 0


def test_weight_limit_and_isolation_rules(store: Store, clinic: dict[str, int]) -> None:
    small = create_kennel(store, actor=ACTOR, name="Small", capacity=1, max_weight_grams=5000)
    with pytest.raises(ValidationError, match="over kennel"):
        reserve_stay(
            store, actor=ACTOR, animal_id=clinic["animal_id"], kennel_id=int(small["id"]), **WINDOW
        )
    with pytest.raises(ValidationError, match="capacity 1"):
        create_kennel(store, actor=ACTOR, name="Iso", capacity=3, isolation=True)


def test_stay_status_machine(store: Store, clinic: dict[str, int]) -> None:
    kennel = create_kennel(store, actor=ACTOR, name="Ward B", capacity=1)
    stay = reserve_stay(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        kennel_id=int(kennel["id"]),
        feeding_notes="twice daily",
        **WINDOW,
    )
    with pytest.raises(InvalidStateError, match="cannot become"):
        change_stay_status(store, actor=ACTOR, stay_id=int(stay["id"]), new_status="checked_out")
    checked = change_stay_status(
        store,
        actor=ACTOR,
        stay_id=int(stay["id"]),
        new_status="checked_in",
        at="2026-02-01T09:05:00Z",
    )
    assert checked["checked_in_at"] == "2026-02-01T09:05:00Z"
    out = change_stay_status(
        store,
        actor=ACTOR,
        stay_id=int(stay["id"]),
        new_status="checked_out",
        at="2026-02-04T08:00:00Z",
    )
    assert out["status"] == "checked_out"
    assert [s["id"] for s in list_stays(store, overlapping_date="2026-02-02")] == [stay["id"]]
    with pytest.raises(ValidationError, match="after starts"):
        reserve_stay(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            kennel_id=int(kennel["id"]),
            starts_at="2026-03-02T09:00:00Z",
            ends_at="2026-03-01T09:00:00Z",
        )
