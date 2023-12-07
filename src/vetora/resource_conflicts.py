"""Shared resource occupancy: appointments and surgery cases.

Both occupy an animal, a room and named staff for a half-open window,
so the clash rule lives once here and neither domain can double-book
the other's resources. Cancelled/no-show appointments and cancelled/
postponed cases free their slot; completed and discharged work keeps
it, because it really happened.
"""

from __future__ import annotations

import json
from datetime import datetime

from vetora.errors import ConflictError
from vetora.store import Store
from vetora.validation import format_instant

APPOINTMENT_BLOCKING_STATUSES = ("booked", "checked_in", "completed")
# Surgery statuses that hold their theatre/team/animal; cancelled and
# postponed cases free the slot, discharged ones really happened.
SURGERY_BLOCKING_STATUSES = (
    "scheduled",
    "admitted",
    "anaesthetised",
    "in_progress",
    "recovery",
    "discharged",
)


def refuse_resource_conflicts(
    store: Store,
    *,
    animal_id: int,
    room_id: int,
    staff: tuple[tuple[int, str], ...],
    start: datetime,
    end: datetime,
    room_label: str = "room",
    exclude_appointment_id: int | None = None,
    exclude_surgery_case_id: int | None = None,
) -> None:
    """Refuse a window that double-books animal, room/theatre or staff.

    One set-based UNION over appointments and surgery cases, half-open
    on both. ``staff`` pairs each person with the label their clash
    should name (veterinarian, surgeon, anaesthetist); staff clashes
    report before room, room before animal, as appointments always did.
    """
    staff_ids = json.dumps([staff_id for staff_id, _label in staff])
    rows = store.connection.execute(
        "SELECT source, id, animal_id, room_id, staff_a, staff_b, starts_at, ends_at FROM ("
        " SELECT 'appointment' AS source, id, animal_id, room_id,"
        "  veterinarian_id AS staff_a, NULL AS staff_b, starts_at, ends_at"
        "  FROM appointments"
        "  WHERE status IN (SELECT value FROM json_each(?))"
        "  AND starts_at < ? AND ends_at > ? AND (? IS NULL OR id != ?)"
        " UNION ALL"
        " SELECT 'surgery case', id, animal_id, theatre_room_id,"
        "  surgeon_id, anaesthetist_id, starts_at, ends_at"
        "  FROM surgery_cases"
        "  WHERE status IN (SELECT value FROM json_each(?))"
        "  AND starts_at < ? AND ends_at > ? AND (? IS NULL OR id != ?)"
        ") WHERE animal_id = ? OR room_id = ?"
        " OR staff_a IN (SELECT value FROM json_each(?))"
        " OR staff_b IN (SELECT value FROM json_each(?))"
        " ORDER BY starts_at, source, id",
        (
            json.dumps(list(APPOINTMENT_BLOCKING_STATUSES)),
            format_instant(end),
            format_instant(start),
            exclude_appointment_id,
            exclude_appointment_id,
            json.dumps(list(SURGERY_BLOCKING_STATUSES)),
            format_instant(end),
            format_instant(start),
            exclude_surgery_case_id,
            exclude_surgery_case_id,
            animal_id,
            room_id,
            staff_ids,
            staff_ids,
        ),
    ).fetchall()
    for row in rows:
        resource = next(
            (label for staff_id, label in staff if staff_id in (row["staff_a"], row["staff_b"])),
            room_label if row["room_id"] == room_id else "animal",
        )
        raise ConflictError(
            f"{resource} is already booked by {row['source']} {row['id']}"
            f" from {row['starts_at']} to {row['ends_at']}"
        )
