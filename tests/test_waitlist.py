"""Rescheduling and waitlist promotion through the domain layer."""

from __future__ import annotations

import pytest

from pawkeeper.errors import ConflictError, InvalidStateError, ValidationError
from pawkeeper.scheduling import change_status, reschedule_appointment
from pawkeeper.store import Store
from pawkeeper.waitlist import (
    add_waitlist_entry,
    cancel_waitlist_entry,
    expire_waitlist,
    list_waitlist,
    promote_waitlist_entry,
)
from tests.conftest import ACTOR, actor_values, book_clinic_appointment, merged


def book(store: Store, clinic: dict[str, int], starts_at: str) -> dict[str, object]:
    return book_clinic_appointment(store, clinic, starts_at=starts_at, reason="check")


def entry_for(store: Store, clinic: dict[str, int], **overrides: object) -> dict[str, object]:
    """A waiting entry for the fixture animal, 09:00-12:00 unless overridden."""
    values = actor_values(
        animal_id=clinic["animal_id"],
        earliest_at="2026-01-05T09:00:00Z",
        latest_at="2026-01-05T12:00:00Z",
        reason="check",
    )
    return add_waitlist_entry(store, **merged(values, overrides))  # type: ignore[arg-type]


def promote(
    store: Store,
    entry: dict[str, object],
    starts_at: str = "2026-01-05T10:00:00Z",
    **overrides: object,
) -> dict[str, object]:
    values = actor_values(entry_id=int(entry["id"]), starts_at=starts_at)  # type: ignore[arg-type]
    return promote_waitlist_entry(store, **merged(values, overrides))  # type: ignore[arg-type]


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
    entry = entry_for(
        store,
        clinic,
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
    entry = entry_for(
        store,
        clinic,
        veterinarian_id=clinic["veterinarian_id"],
        room_id=clinic["room_id"],
    )
    with pytest.raises(ConflictError):
        promote(store, entry)
    assert [row["id"] for row in list_waitlist(store)] == [entry["id"]]


def test_waitlist_cancel_and_expire(store: Store, clinic: dict[str, int]) -> None:
    first = entry_for(store, clinic, latest_at="2026-01-05T10:00:00Z")
    second = entry_for(
        store,
        clinic,
        earliest_at="2026-01-06T09:00:00Z",
        latest_at="2026-01-06T10:00:00Z",
    )
    cancelled = cancel_waitlist_entry(store, actor=ACTOR, entry_id=int(first["id"]))
    assert cancelled["status"] == "cancelled"
    outcome = expire_waitlist(store, actor=ACTOR, before="2026-01-07T00:00:00Z")
    assert outcome["expired"] == 1
    assert list_waitlist(store) == []
    assert list_waitlist(store, status="expired")[0]["id"] == second["id"]
    with pytest.raises(ValidationError, match="latest at must be after"):
        entry_for(
            store,
            clinic,
            earliest_at="2026-01-05T10:00:00Z",
            latest_at="2026-01-05T09:00:00Z",
        )


def test_waitlist_validation_refuses_bad_preferences(store: Store, clinic: dict[str, int]) -> None:
    with pytest.raises(ValidationError, match="not a veterinarian"):
        entry_for(
            store,
            clinic,
            latest_at="2026-01-05T10:00:00Z",
            veterinarian_id=clinic["nurse_id"],
        )
    entry = entry_for(store, clinic)
    # No preferences on the entry and none from the caller: refuse, never guess.
    with pytest.raises(ValidationError, match="give a veterinarian id"):
        promote(store, entry)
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
