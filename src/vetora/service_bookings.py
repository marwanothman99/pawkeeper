"""Service bookings: grooming and daycare appointments in an area.

Capacity is concurrent and half-open: overlapping ``booked``,
``checked_in`` and ``completed`` bookings count against the area
(completed work really happened, as with appointments), while
cancelled and no-show bookings free their space, and a booking that
starts exactly when another ends does not clash. An animal cannot
be in two areas at once. A booking against a package purchase
reserves one session - pending bookings plus sessions already used
may not exceed the package total - and the session is consumed
exactly once, on completion, never on check-in. The purchase kind
must match the area kind, and the booking must start inside the
purchase validity window.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import now_iso, row_dict
from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from vetora.registry import get_animal
from vetora.service_purchases import consume_purchase_session, reserve_purchase_session
from vetora.services import get_service_area
from vetora.store import Store
from vetora.validation import (
    format_instant,
    optional_text,
    parse_instant,
    require_actor,
    require_choice,
    require_positive_id,
    utc_midnight,
)

BOOKING_STATUSES = ("booked", "checked_in", "completed", "cancelled", "no_show")
BLOCKING_STATUSES = ("booked", "checked_in", "completed")
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "booked": ("checked_in", "cancelled", "no_show"),
    "checked_in": ("completed", "cancelled"),
    "completed": (),
    "cancelled": (),
    "no_show": (),
}
MIN_BOOKING_MINUTES = 15
MAX_BOOKING_HOURS = 72

_BOOKING_SELECT = (
    "SELECT s.id, s.animal_id, a.name AS animal_name, a.species, a.owner_id,"
    " s.area_id, ar.name AS area_name, ar.kind, ar.branch_id,"
    " br.code AS branch_code, s.package_purchase_id, s.starts_at,"
    " s.ends_at, s.status, s.notes, s.created_by, s.checked_in_at,"
    " s.completed_at, s.created_at FROM service_bookings s"
    " JOIN animals a ON a.id = s.animal_id"
    " JOIN service_areas ar ON ar.id = s.area_id"
    " JOIN branches br ON br.id = ar.branch_id"
)


def _refuse_overweight(animal: dict[str, Any], area: dict[str, Any]) -> None:
    limit = area["max_weight_grams"]
    if limit is None:
        return
    if animal["weight_grams"] is None:
        raise ValidationError(
            f"area {area['name']} has a weight limit but animal"
            f" {animal['id']} has no recorded weight"
        )
    if int(animal["weight_grams"]) > int(limit):
        raise ValidationError(
            f"animal weighs {animal['weight_grams']}g, over area"
            f" {area['name']} limit of {limit}g"
        )


def book_service(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    area_id: int,
    starts_at: str,
    ends_at: str,
    package_purchase_id: int | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    start = parse_instant(starts_at, field="starts at")
    end = parse_instant(ends_at, field="ends at")
    if end <= start:
        raise ValidationError("ends at must be after starts at")
    if end - start < timedelta(minutes=MIN_BOOKING_MINUTES):
        raise ValidationError(f"a booking must run at least {MIN_BOOKING_MINUTES} minutes")
    if end - start > timedelta(hours=MAX_BOOKING_HOURS):
        raise ValidationError(f"a booking must run at most {MAX_BOOKING_HOURS} hours")
    clean_notes = optional_text(notes, field="notes", max_length=1000)
    with store.transaction():
        animal = get_animal(store, animal_id)
        area = get_service_area(store, area_id)
        if not area["active"]:
            raise InvalidStateError(f"service area {area['name']} is inactive")
        resolve_branch(store, int(area["branch_id"]), require_active=True)
        _refuse_overweight(animal, area)
        if package_purchase_id is not None:
            reserve_purchase_session(
                store,
                purchase_id=package_purchase_id,
                animal_id=animal_id,
                area=area,
                starts_on=start.date().isoformat(),
            )
        overlapping = store.connection.execute(
            "SELECT id, animal_id, area_id, starts_at, ends_at"
            " FROM service_bookings"
            " WHERE status IN (SELECT value FROM json_each(?))"
            " AND starts_at < ? AND ends_at > ?"
            " AND (animal_id = ? OR area_id = ?) ORDER BY starts_at, id",
            (
                json.dumps(list(BLOCKING_STATUSES)),
                format_instant(end),
                format_instant(start),
                animal_id,
                area_id,
            ),
        ).fetchall()
        for row in overlapping:
            if int(row["animal_id"]) == animal_id:
                raise ConflictError(
                    f"animal is already booked in service booking {row['id']}"
                    f" from {row['starts_at']} to {row['ends_at']}"
                )
        in_area = [row for row in overlapping if int(row["area_id"]) == area_id]
        if len(in_area) >= int(area["capacity"]):
            raise ConflictError(
                f"area {area['name']} is full (capacity {area['capacity']}) in that window"
            )
        cursor = store.connection.execute(
            "INSERT INTO service_bookings (animal_id, area_id,"
            " package_purchase_id, starts_at, ends_at, status, notes,"
            " created_by, created_at) VALUES (?, ?, ?, ?, ?, 'booked', ?, ?, ?)",
            (
                animal_id,
                area_id,
                package_purchase_id,
                format_instant(start),
                format_instant(end),
                clean_notes,
                actor,
                now_iso(),
            ),
        )
        booking_id = int(cursor.lastrowid or 0)
        store.audit(actor, "book", "service_booking", booking_id, str(area["name"]), now_iso())
    return get_service_booking(store, booking_id)


def get_service_booking(store: Store, booking_id: int) -> dict[str, Any]:
    require_positive_id(booking_id, field="service booking id")
    row = store.connection.execute(_BOOKING_SELECT + " WHERE s.id = ?", (booking_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"service booking {booking_id} does not exist")
    return row_dict(row)


def list_service_bookings(
    store: Store,
    *,
    animal_id: int | None = None,
    area_id: int | None = None,
    status: str | None = None,
    overlapping_date: str | None = None,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    require_choice(status, BOOKING_STATUSES, field="status")
    if limit <= 0:
        raise ValidationError("limit must be positive")
    day_start = day_end = None
    if overlapping_date is not None:
        midnight = utc_midnight(overlapping_date)
        day_start = format_instant(midnight)
        day_end = format_instant(midnight + timedelta(days=1))
    branch_id = branch_filter_id(store, branch)
    rows = store.connection.execute(
        _BOOKING_SELECT + " WHERE (? IS NULL OR s.animal_id = ?)"
        " AND (? IS NULL OR s.area_id = ?)"
        " AND (? IS NULL OR s.status = ?)"
        " AND (? IS NULL OR ar.branch_id = ?)"
        " AND (? IS NULL OR (s.starts_at < ? AND s.ends_at > ?))"
        " ORDER BY s.starts_at, s.id LIMIT ?",
        (
            animal_id,
            animal_id,
            area_id,
            area_id,
            status,
            status,
            branch_id,
            branch_id,
            day_start,
            day_end,
            day_start,
            limit,
        ),
    ).fetchall()
    return [row_dict(row) for row in rows]


def change_booking_status(
    store: Store, *, actor: str, booking_id: int, new_status: str, at: str | None = None
) -> dict[str, Any]:
    actor = require_actor(actor)
    require_choice(new_status, BOOKING_STATUSES, field="status")
    stamp = format_instant(parse_instant(at, field="at")) if at else now_iso()
    with store.transaction():
        booking = get_service_booking(store, booking_id)
        allowed = TRANSITIONS[str(booking["status"])]
        if new_status not in allowed:
            raise InvalidStateError(
                f"service booking {booking_id} is {booking['status']}"
                f" and cannot become {new_status}"
                + (f"; allowed: {', '.join(allowed)}" if allowed else "; it is final")
            )
        if new_status == "checked_in":
            store.connection.execute(
                "UPDATE service_bookings SET status = ?, checked_in_at = ? WHERE id = ?",
                (new_status, stamp, booking_id),
            )
        elif new_status == "completed":
            if booking["checked_in_at"] and stamp < str(booking["checked_in_at"]):
                raise ValidationError("completion must not be before check-in")
            consume_purchase_session(store, booking)
            store.connection.execute(
                "UPDATE service_bookings SET status = ?, completed_at = ? WHERE id = ?",
                (new_status, stamp, booking_id),
            )
        else:
            store.connection.execute(
                "UPDATE service_bookings SET status = ? WHERE id = ?",
                (new_status, booking_id),
            )
        store.audit(
            actor,
            "status",
            "service_booking",
            booking_id,
            f"{booking['status']} -> {new_status}",
            now_iso(),
        )
    return get_service_booking(store, booking_id)
