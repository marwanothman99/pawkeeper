"""Appointment waitlist: animals waiting for a slot that fits.

An entry records the window the owner can accept, the duration needed
and optionally a preferred veterinarian or room. Promotion books a real
appointment through the normal conflict rules inside the same
transaction, so a waitlist entry can never double-book a resource; if
the offered slot conflicts, the entry stays waiting.
"""

from __future__ import annotations

from datetime import timedelta

from vetora.branches import require_same_branch, resolve_branch
from vetora.common import audit_now, fetch_result, fetch_results, now_iso
from vetora.errors import InvalidStateError, ValidationError
from vetora.registry import get_animal, get_room, require_active_veterinarian
from vetora.results import (
    WaitlistEntry,
    WaitlistExpiry,
    WaitlistPromotion,
    waitlist_entry_from_row,
)
from vetora.scheduling import MAX_MINUTES, MIN_MINUTES, book_appointment
from vetora.store import Store
from vetora.validation import (
    format_instant,
    parse_instant,
    require_actor,
    require_choice,
    require_limit,
    require_positive_id,
    require_text,
)

WAITLIST_STATUSES = ("waiting", "booked", "cancelled", "expired")

_SELECT = (
    "SELECT w.id, w.animal_id, a.name AS animal_name, w.veterinarian_id,"
    " w.room_id, w.earliest_at, w.latest_at, w.duration_minutes, w.reason,"
    " w.status, w.appointment_id, w.created_at"
    " FROM waitlist_entries w JOIN animals a ON a.id = w.animal_id"
)


def add_waitlist_entry(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    earliest_at: str,
    latest_at: str,
    duration_minutes: int = 30,
    reason: str,
    veterinarian_id: int | None = None,
    room_id: int | None = None,
) -> WaitlistEntry:
    actor = require_actor(actor)
    clean_reason = require_text(reason, field="reason", max_length=300)
    earliest = parse_instant(earliest_at, field="earliest at")
    latest = parse_instant(latest_at, field="latest at")
    if latest <= earliest:
        raise ValidationError("latest at must be after earliest at")
    if not MIN_MINUTES <= duration_minutes <= MAX_MINUTES:
        raise ValidationError(f"duration must be between {MIN_MINUTES} and {MAX_MINUTES} minutes")
    with store.transaction():
        get_animal(store, animal_id)
        veterinarian = (
            require_active_veterinarian(store, veterinarian_id)
            if veterinarian_id is not None
            else None
        )
        room = get_room(store, room_id) if room_id is not None else None
        # Refuse now rather than at promotion when the entry could
        # never book. A rota-enforced room branch is the exception:
        # a published shift there can authorise a visiting vet, and
        # promotion re-checks cover through the booking rules.
        if (
            veterinarian is not None
            and room is not None
            and not resolve_branch(store, room["branch_id"])["rota_enforced"]
        ):
            require_same_branch(veterinarian, room)
        cursor = store.connection.execute(
            "INSERT INTO waitlist_entries (animal_id, veterinarian_id, room_id,"
            " earliest_at, latest_at, duration_minutes, reason, status, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'waiting', ?)",
            (
                animal_id,
                veterinarian_id,
                room_id,
                format_instant(earliest),
                format_instant(latest),
                duration_minutes,
                clean_reason,
                now_iso(),
            ),
        )
        entry_id = int(cursor.lastrowid or 0)
        audit_now(store, actor, "waitlist_add", "waitlist_entry", entry_id, clean_reason)
    return get_waitlist_entry(store, entry_id)


def get_waitlist_entry(store: Store, entry_id: int) -> WaitlistEntry:
    require_positive_id(entry_id, field="waitlist entry id")
    return fetch_result(
        store,
        _SELECT + " WHERE w.id = ?",
        (entry_id,),
        missing=f"waitlist entry {entry_id} does not exist",
        convert=waitlist_entry_from_row,
    )


def list_waitlist(
    store: Store, *, status: str | None = "waiting", limit: int = 200
) -> list[WaitlistEntry]:
    """Waiting entries first-come first-served unless a status is given."""
    require_choice(status, WAITLIST_STATUSES, field="status", include_value=False)
    require_limit(limit)
    return fetch_results(
        store,
        _SELECT + " WHERE (? IS NULL OR w.status = ?) ORDER BY w.created_at, w.id LIMIT ?",
        (status, status, limit),
        convert=waitlist_entry_from_row,
    )


def cancel_waitlist_entry(store: Store, *, actor: str, entry_id: int) -> WaitlistEntry:
    actor = require_actor(actor)
    with store.transaction():
        entry = get_waitlist_entry(store, entry_id)
        if entry["status"] != "waiting":
            raise InvalidStateError(
                f"waitlist entry {entry_id} is {entry['status']} and cannot be cancelled"
            )
        store.connection.execute(
            "UPDATE waitlist_entries SET status = 'cancelled' WHERE id = ?", (entry_id,)
        )
        audit_now(store, actor, "waitlist_cancel", "waitlist_entry", entry_id, "")
    return get_waitlist_entry(store, entry_id)


def expire_waitlist(store: Store, *, actor: str, before: str) -> WaitlistExpiry:
    """Mark waiting entries whose whole window has passed as expired."""
    actor = require_actor(actor)
    cutoff = format_instant(parse_instant(before, field="before"))
    with store.transaction():
        cursor = store.connection.execute(
            "UPDATE waitlist_entries SET status = 'expired'"
            " WHERE status = 'waiting' AND latest_at <= ?",
            (cutoff,),
        )
        expired = int(cursor.rowcount)
        audit_now(store, actor, "waitlist_expire", "waitlist_entry", 0, f"{expired} expired")
    return {"expired": expired, "before": cutoff}


def promote_waitlist_entry(
    store: Store,
    *,
    actor: str,
    entry_id: int,
    starts_at: str,
    veterinarian_id: int | None = None,
    room_id: int | None = None,
) -> WaitlistPromotion:
    """Book a waiting entry into a concrete slot, atomically.

    The slot must start inside the entry's window and end by its latest
    acceptable time. Veterinarian and room fall back to the entry's
    preferences; when neither the entry nor the caller names one, the
    promotion refuses rather than guessing.
    """
    actor = require_actor(actor)
    start = parse_instant(starts_at, field="starts at")
    with store.transaction():
        entry = get_waitlist_entry(store, entry_id)
        if entry["status"] != "waiting":
            raise InvalidStateError(
                f"waitlist entry {entry_id} is {entry['status']} and cannot be promoted"
            )
        earliest = parse_instant(entry["earliest_at"], field="earliest at")
        latest = parse_instant(entry["latest_at"], field="latest at")
        end = start + timedelta(minutes=entry["duration_minutes"])
        if start < earliest or end > latest:
            raise ValidationError(
                f"slot {format_instant(start)} to {format_instant(end)} is outside"
                f" the accepted window {entry['earliest_at']} to {entry['latest_at']}"
            )
        vet = veterinarian_id if veterinarian_id is not None else entry["veterinarian_id"]
        room = room_id if room_id is not None else entry["room_id"]
        if vet is None:
            raise ValidationError("give a veterinarian id; the entry has no preference")
        if room is None:
            raise ValidationError("give a room id; the entry has no preference")
        appointment = book_appointment(
            store,
            actor=actor,
            animal_id=entry["animal_id"],
            veterinarian_id=vet,
            room_id=room,
            starts_at=format_instant(start),
            duration_minutes=entry["duration_minutes"],
            reason=entry["reason"],
        )
        store.connection.execute(
            "UPDATE waitlist_entries SET status = 'booked', appointment_id = ? WHERE id = ?",
            (appointment["id"], entry_id),
        )
        audit_now(
            store,
            actor,
            "waitlist_promote",
            "waitlist_entry",
            entry_id,
            f"appointment {appointment['id']}",
        )
    return {"entry": get_waitlist_entry(store, entry_id), "appointment": appointment}
