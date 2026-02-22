import pytest
from tests.conftest import merged

from vetora.errors import ConflictError, InvalidStateError, ValidationError
from vetora.registry import create_animal, create_room, create_staff
from vetora.reporting_daily import daily_summary
from vetora.scheduling import (
    book_appointment,
    change_status,
    list_appointments,
)
from vetora.store import Store

ACTOR = "reception"
START = "2026-01-05T10:00:00Z"


def book(store: Store, clinic: dict[str, int], **overrides: object) -> dict:
    values: dict[str, object] = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "veterinarian_id": clinic["veterinarian_id"],
        "room_id": clinic["room_id"],
        "starts_at": START,
        "duration_minutes": 30,
        "reason": "annual check",
    }
    return book_appointment(store, **merged(values, overrides))  # type: ignore[arg-type]


def test_booking_computes_end_and_names(store: Store, clinic: dict[str, int]) -> None:
    appointment = book(store, clinic)
    assert appointment["ends_at"] == "2026-01-05T10:30:00Z"
    assert appointment["status"] == "booked"
    assert appointment["animal_name"] == "Biscuit"
    assert appointment["veterinarian_name"] == "Grace Hopper"


def test_back_to_back_appointments_do_not_conflict(store: Store, clinic: dict[str, int]) -> None:
    book(store, clinic)
    second = book(store, clinic, starts_at="2026-01-05T10:30:00Z")
    assert second["starts_at"] == "2026-01-05T10:30:00Z"


@pytest.mark.parametrize(
    "overrides",
    [
        {"starts_at": "2026-01-05T10:15:00Z"},
        {"starts_at": "2026-01-05T09:45:00Z", "duration_minutes": 30},
        {"starts_at": "2026-01-05T10:00:00Z", "duration_minutes": 60},
    ],
)
def test_overlapping_booking_conflicts(
    store: Store, clinic: dict[str, int], overrides: dict[str, object]
) -> None:
    book(store, clinic)
    with pytest.raises(ConflictError, match="already booked"):
        book(store, clinic, **overrides)


def test_room_clash_blocks_even_with_another_vet_and_animal(
    store: Store, clinic: dict[str, int]
) -> None:
    book(store, clinic)
    other_vet = create_staff(
        store,
        actor=ACTOR,
        full_name="Marie Curie",
        role="veterinarian",
        email="marie@example.com",
    )
    other_animal = create_animal(
        store, actor=ACTOR, owner_id=clinic["owner_id"], name="Pepper", species="cat"
    )
    with pytest.raises(ConflictError, match="room"):
        book(
            store,
            clinic,
            animal_id=other_animal["id"],
            veterinarian_id=other_vet["id"],
        )
    other_room = create_room(store, actor=ACTOR, name="Consult 2", kind="consult")
    booked = book(
        store,
        clinic,
        animal_id=other_animal["id"],
        veterinarian_id=other_vet["id"],
        room_id=other_room["id"],
    )
    assert booked["room_name"] == "Consult 2"


def test_nurse_cannot_be_booked_as_veterinarian(store: Store, clinic: dict[str, int]) -> None:
    with pytest.raises(ValidationError, match="not a veterinarian"):
        book(store, clinic, veterinarian_id=clinic["nurse_id"])


def test_duration_bounds(store: Store, clinic: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        book(store, clinic, duration_minutes=4)
    with pytest.raises(ValidationError):
        book(store, clinic, duration_minutes=721)


def test_status_machine_and_slot_release(store: Store, clinic: dict[str, int]) -> None:
    appointment = book(store, clinic)
    with pytest.raises(InvalidStateError, match="cannot become completed"):
        change_status(store, actor=ACTOR, appointment_id=appointment["id"], new_status="completed")
    change_status(store, actor=ACTOR, appointment_id=appointment["id"], new_status="checked_in")
    done = change_status(
        store, actor=ACTOR, appointment_id=appointment["id"], new_status="completed"
    )
    assert done["status"] == "completed"
    with pytest.raises(InvalidStateError, match="final"):
        change_status(store, actor=ACTOR, appointment_id=appointment["id"], new_status="cancelled")

    second = book(store, clinic, starts_at="2026-01-05T11:00:00Z")
    change_status(store, actor=ACTOR, appointment_id=second["id"], new_status="cancelled")
    rebooked = book(store, clinic, starts_at="2026-01-05T11:00:00Z")
    assert rebooked["status"] == "booked"


def test_listing_filters_and_daily_summary(store: Store, clinic: dict[str, int]) -> None:
    book(store, clinic)
    book(store, clinic, starts_at="2026-01-05T11:00:00Z", duration_minutes=45)
    book(store, clinic, starts_at="2026-01-06T10:00:00Z")
    assert len(list_appointments(store, on_date="2026-01-05")) == 2
    assert len(list_appointments(store, status="booked")) == 3
    summary = daily_summary(store, on_date="2026-01-05")
    assert summary["by_status"] == {"booked": 2}
    assert summary["by_veterinarian"] == [
        {
            "veterinarian_id": clinic["veterinarian_id"],
            "veterinarian_name": "Grace Hopper",
            "appointments": 2,
            "booked_minutes": 75,
        }
    ]
