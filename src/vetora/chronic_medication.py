"""Medication schedules and adherence for chronic conditions.

A schedule is one drug prescribed for one condition over a window:
active, paused or stopped (final). The same drug cannot be
scheduled twice over overlapping windows for one condition - a dose
change is a new schedule after the old one stops, so the record
shows what was prescribed when. Paused schedules still block an
overlap; pausing is not stopping.

Adherence logging and reporting live in
``vetora.chronic_adherence``.
"""

from __future__ import annotations

from datetime import date

from vetora.chronic import get_condition, require_open_condition
from vetora.common import (
    audit_now,
    audit_status,
    fetch_result,
    fetch_results,
    insert_or_conflict,
    now_iso,
    require_transition,
)
from vetora.errors import NotFoundError, ValidationError
from vetora.registry import require_active_veterinarian
from vetora.results_chronic import (
    MedicationSchedule,
    schedule_from_row,
)
from vetora.store import Store
from vetora.validation import (
    parse_date,
    require_actor,
    require_bounded_int,
    require_choice,
    require_limit,
    require_not_future,
    require_positive_id,
    require_text,
    utc_today,
)

SCHEDULE_STATUSES = ("active", "paused", "stopped")
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "active": ("paused", "stopped"),
    "paused": ("active", "stopped"),
    "stopped": (),
}
SCHEDULE_SELECT = (
    "SELECT m.id, m.condition_id, m.medicine_id, m.drug_name,"
    " m.dose_text, m.frequency_per_day, m.starts_on, m.ends_on,"
    " m.status, m.prescribed_by, s.full_name AS prescribed_by_name,"
    " m.created_by, m.created_at FROM medication_schedules m"
    " JOIN staff s ON s.id = m.prescribed_by"
)
_FAR_FUTURE = "9999-12-31"


def _require_no_overlap(
    store: Store,
    *,
    condition_id: int,
    drug_name: str,
    starts: date,
    ends: date | None,
    exclude_id: int | None = None,
) -> None:
    clash = store.connection.execute(
        "SELECT id, drug_name, starts_on, ends_on FROM medication_schedules"
        " WHERE condition_id = ? AND status != 'stopped'"
        " AND lower(drug_name) = lower(?)"
        " AND starts_on <= ? AND COALESCE(ends_on, ?) >= ?"
        " AND (? IS NULL OR id != ?)",
        (
            condition_id,
            drug_name,
            (ends or date.max).isoformat(),
            _FAR_FUTURE,
            starts.isoformat(),
            exclude_id,
            exclude_id,
        ),
    ).fetchone()
    if clash is not None:
        raise ValidationError(
            f"schedule {clash[0]} already covers {clash[1]} for condition"
            f" {condition_id} from {clash[2]} to {clash[3] or 'open-ended'};"
            " stop it before scheduling the same drug again"
        )


def create_schedule(
    store: Store,
    *,
    actor: str,
    condition_id: int,
    drug_name: str,
    dose_text: str,
    frequency_per_day: int,
    starts_on: str,
    prescribed_by: int,
    ends_on: str | None = None,
    medicine_id: int | None = None,
) -> MedicationSchedule:
    actor = require_actor(actor)
    drug = require_text(drug_name, field="drug name", max_length=120)
    dose = require_text(dose_text, field="dose", max_length=120)
    frequency = require_bounded_int(
        frequency_per_day, field="frequency per day", minimum=1, maximum=6
    )
    starts = parse_date(starts_on, field="starts on")
    ends = parse_date(ends_on, field="ends on") if ends_on else None
    if ends is not None and ends < starts:
        raise ValidationError("ends on must not be before starts on")
    with store.transaction():
        require_open_condition(store, condition_id)
        require_active_veterinarian(store, prescribed_by)
        if medicine_id is not None:
            require_positive_id(medicine_id, field="medicine id")
            found = store.connection.execute(
                "SELECT id FROM medicines WHERE id = ?", (medicine_id,)
            ).fetchone()
            if found is None:
                raise NotFoundError(f"medicine {medicine_id} does not exist")
        _require_no_overlap(
            store, condition_id=condition_id, drug_name=drug, starts=starts, ends=ends
        )
        schedule_id = insert_or_conflict(
            store,
            "INSERT INTO medication_schedules (condition_id, medicine_id,"
            " drug_name, dose_text, frequency_per_day, starts_on, ends_on,"
            " status, prescribed_by, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)",
            (
                condition_id,
                medicine_id,
                drug,
                dose,
                frequency,
                starts.isoformat(),
                ends.isoformat() if ends else None,
                prescribed_by,
                actor,
                now_iso(),
            ),
            conflict="medication schedule conflicts with an existing record",
        )
        audit_now(store, actor, "create", "medication_schedule", schedule_id, drug)
    return get_schedule(store, schedule_id)


def get_schedule(store: Store, schedule_id: int) -> MedicationSchedule:
    require_positive_id(schedule_id, field="medication schedule id")
    return fetch_result(
        store,
        SCHEDULE_SELECT + " WHERE m.id = ?",
        (schedule_id,),
        missing=f"medication schedule {schedule_id} does not exist",
        convert=schedule_from_row,
    )


def list_schedules(
    store: Store,
    *,
    condition_id: int,
    status: str | None = None,
    limit: int = 200,
) -> list[MedicationSchedule]:
    get_condition(store, condition_id)
    require_choice(status, SCHEDULE_STATUSES, field="status", include_value=False)
    require_limit(limit)
    return fetch_results(
        store,
        SCHEDULE_SELECT + " WHERE m.condition_id = :condition"
        " AND (:status IS NULL OR m.status = :status)"
        " ORDER BY m.starts_on, m.id LIMIT :limit",
        {"condition": condition_id, "status": status, "limit": limit},
        convert=schedule_from_row,
    )


def change_schedule_status(
    store: Store,
    *,
    actor: str,
    schedule_id: int,
    new_status: str,
    on: str | None = None,
) -> MedicationSchedule:
    """Pause, resume or stop; stopping closes the window at ``on``."""
    actor = require_actor(actor)
    require_choice(new_status, SCHEDULE_STATUSES, field="status", include_value=False)
    day = require_not_future(parse_date(on, field="on"), field="on") if on else utc_today()
    with store.transaction():
        schedule = get_schedule(store, schedule_id)
        require_transition(
            TRANSITIONS,
            label=f"medication schedule {schedule_id}",
            current=schedule["status"],
            new_status=new_status,
        )
        ends_on = schedule["ends_on"]
        if new_status == "stopped":
            if day < parse_date(schedule["starts_on"], field="starts on"):
                raise ValidationError("stop date must not be before the schedule starts")
            if ends_on is None or day.isoformat() < ends_on:
                ends_on = day.isoformat()
        store.connection.execute(
            "UPDATE medication_schedules SET status = ?, ends_on = ? WHERE id = ?",
            (new_status, ends_on, schedule_id),
        )
        audit_status(
            store,
            actor=actor,
            entity="medication_schedule",
            entity_id=schedule_id,
            current=schedule["status"],
            new_status=new_status,
        )
    return get_schedule(store, schedule_id)
