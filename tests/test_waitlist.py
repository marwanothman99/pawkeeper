"""Rescheduling and waitlist promotion through the domain layer."""

from __future__ import annotations

import pytest
from tests.conftest import ACTOR

from vetora.errors import ConflictError, InvalidStateError, ValidationError
from vetora.scheduling import book_appointment, change_status, reschedule_appointment
from vetora.store import Store
from vetora.waitlist import (
    add_waitlist_entry,
    cancel_waitlist_entry,
    expire_waitlist,
    list_waitlist,
    promote_waitlist_entry,
)


def book(store: Store, clinic: dict[str, int], starts_at: str) -> dict[str, object]:
    return book_appointment(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=clinic["veterinarian_id"],
        room_id=clinic["room_id"],
        starts_at=starts_at,
        duration_minutes=30,
        reason="check",
    )


def test_reschedule_moves_slot_and_frees_the_old_one(store: Store, clinic: dict[str, int]) -> None:
    appointment = book(store, clinic, "2026-01-05T10:00:00Z")
    moved = reschedule_appointment(
        store,
        actor=ACTOR,
        appointment_id=int(appointment["id"]),
        starts_at="2026-01-05T11:00:00Z",
    )
    assert moved["starts_at"] == "2026-01-05T11:00:00Z"
    assert moved["ends_at"] == "2026-01-05T11:30:00Z"
    # The old slot is free again for the same resources.
    book(store, clinic, "2026-01-05T10:00:00Z")


def test_reschedule_refuses_conflicts_and_finished_appointments(
    store: Store, clinic: dict[str, int]
) -> None:
    first = book(store, clinic, "2026-01-05T10:00:00Z")
    book(store, clinic, "2026-01-05T11:00:00Z")
    with pytest.raises(ConflictError, match="already booked"):
        reschedule_appointment(
            store,
            actor=ACTOR,
            appointment_id=int(first["id"]),
            starts_at="2026-01-05T11:00:00Z",
        )
    with pytest.raises(ValidationError, match="nothing to move"):
        reschedule_appointment(
            store,
            actor=ACTOR,
            appointment_id=int(first["id"]),
            starts_at="2026-01-05T10:00:00Z",
        )
    change_status(store, actor=ACTOR, appointment_id=int(first["id"]), new_status="cancelled")
    with pytest.raises(InvalidStateError, match="only booked"):
        reschedule_appointment(
            store,
            actor=ACTOR,
            appointment_id=int(first["id"]),
            starts_at="2026-01-05T12:00:00Z",
        )


def test_waitlist_promotion_books_inside_the_window(store: Store, clinic: dict[str, int]) -> None:
    entry = add_waitlist_entry(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        earliest_at="2026-01-05T09:00:00Z",
        latest_at="2026-01-05T12:00:00Z",
        duration_minutes=30,
        reason="dental check",
        veterinarian_id=clinic["veterinarian_id"],
        room_id=clinic["room_id"],
    )
    assert [row["id"] for row in list_waitlist(store)] == [entry["id"]]
    with pytest.raises(ValidationError, match="outside the accepted window"):
        promote_waitlist_entry(
            store,
            actor=ACTOR,
            entry_id=int(entry["id"]),
            starts_at="2026-01-05T11:45:00Z",
        )
    result = promote_waitlist_entry(
        store, actor=ACTOR, entry_id=int(entry["id"]), starts_at="2026-01-05T10:00:00Z"
    )
    assert result["entry"]["status"] == "booked"
    assert result["appointment"]["starts_at"] == "2026-01-05T10:00:00Z"
    assert list_waitlist(store) == []
    with pytest.raises(InvalidStateError, match="cannot be promoted"):
        promote_waitlist_entry(
            store,
            actor=ACTOR,
            entry_id=int(entry["id"]),
            starts_at="2026-01-05T11:00:00Z",
        )


def test_waitlist_conflict_keeps_entry_waiting(store: Store, clinic: dict[str, int]) -> None:
    book(store, clinic, "2026-01-05T10:00:00Z")
    entry = add_waitlist_entry(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        earliest_at="2026-01-05T09:00:00Z",
        latest_at="2026-01-05T12:00:00Z",
        reason="check",
        veterinarian_id=clinic["veterinarian_id"],
        room_id=clinic["room_id"],
    )
    with pytest.raises(ConflictError):
        promote_waitlist_entry(
            store,
            actor=ACTOR,
            entry_id=int(entry["id"]),
            starts_at="2026-01-05T10:00:00Z",
        )
    assert [row["id"] for row in list_waitlist(store)] == [entry["id"]]


def test_waitlist_cancel_and_expire(store: Store, clinic: dict[str, int]) -> None:
    first = add_waitlist_entry(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        earliest_at="2026-01-05T09:00:00Z",
        latest_at="2026-01-05T10:00:00Z",
        reason="check",
    )
    second = add_waitlist_entry(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        earliest_at="2026-01-06T09:00:00Z",
        latest_at="2026-01-06T10:00:00Z",
        reason="check",
    )
    cancelled = cancel_waitlist_entry(store, actor=ACTOR, entry_id=int(first["id"]))
    assert cancelled["status"] == "cancelled"
    outcome = expire_waitlist(store, actor=ACTOR, before="2026-01-07T00:00:00Z")
    assert outcome["expired"] == 1
    assert list_waitlist(store) == []
    assert list_waitlist(store, status="expired")[0]["id"] == second["id"]
    with pytest.raises(ValidationError, match="latest at must be after"):
        add_waitlist_entry(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            earliest_at="2026-01-05T10:00:00Z",
            latest_at="2026-01-05T09:00:00Z",
            reason="check",
        )


def test_waitlist_validation_refuses_bad_preferences(store: Store, clinic: dict[str, int]) -> None:
    with pytest.raises(ValidationError, match="not a veterinarian"):
        add_waitlist_entry(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            earliest_at="2026-01-05T09:00:00Z",
            latest_at="2026-01-05T10:00:00Z",
            reason="check",
            veterinarian_id=clinic["nurse_id"],
        )
    entry = add_waitlist_entry(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        earliest_at="2026-01-05T09:00:00Z",
        latest_at="2026-01-05T12:00:00Z",
        reason="check",
    )
    # No preferences on the entry and none from the caller: refuse, never guess.
    with pytest.raises(ValidationError, match="give a veterinarian id"):
        promote_waitlist_entry(
            store,
            actor=ACTOR,
            entry_id=int(entry["id"]),
            starts_at="2026-01-05T10:00:00Z",
        )
    with pytest.raises(ValidationError, match="give a room id"):
        promote_waitlist_entry(
            store,
            actor=ACTOR,
            entry_id=int(entry["id"]),
            starts_at="2026-01-05T10:00:00Z",
            veterinarian_id=clinic["veterinarian_id"],
        )
    with pytest.raises(ValidationError, match="status must be one of"):
        list_waitlist(store, status="pending")
