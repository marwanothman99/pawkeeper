"""Vaccinations and booster due-date rules.

Only the most recent dose of each vaccine counts for reminders: an old
due date superseded by a booster must not put the animal back on the
due list.
"""

from __future__ import annotations

from datetime import timedelta

from vetora.clinical import get_visit
from vetora.common import audit_now, fetch_result, fetch_results, insert_or_conflict, now_iso
from vetora.errors import ValidationError
from vetora.registry import get_animal, get_staff
from vetora.results import (
    Vaccination,
    VaccinationDue,
    vaccination_due_from_row,
    vaccination_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_date,
    require_actor,
    require_limit,
    require_positive_id,
    require_text,
)

MAX_INTERVAL_DAYS = 3650


def require_interval_days(interval_days: int) -> int:
    """A booster/plan interval inside the shared 1..3650-day bounds."""
    if not 1 <= interval_days <= MAX_INTERVAL_DAYS:
        raise ValidationError(f"interval must be between 1 and {MAX_INTERVAL_DAYS} days")
    return interval_days


def record_vaccination(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    vaccine: str,
    administered_on: str,
    interval_days: int,
    administered_by: int,
    batch: str | None = None,
    visit_id: int | None = None,
) -> Vaccination:
    actor = require_actor(actor)
    clean_vaccine = require_text(vaccine, field="vaccine", max_length=120)
    given = parse_date(administered_on, field="administered on")
    require_interval_days(interval_days)
    clean_batch = optional_text(batch, field="batch", max_length=64)
    due = given + timedelta(days=interval_days)
    with store.transaction():
        get_animal(store, animal_id)
        get_staff(store, administered_by)
        if visit_id is not None:
            visit = get_visit(store, visit_id)
            if visit["animal_id"] != animal_id:
                raise ValidationError("visit is for a different animal")
        vaccination_id = insert_or_conflict(
            store,
            "INSERT INTO vaccinations (animal_id, visit_id, vaccine, batch, administered_on,"
            " due_on, administered_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                animal_id,
                visit_id,
                clean_vaccine,
                clean_batch,
                given.isoformat(),
                due.isoformat(),
                administered_by,
                now_iso(),
            ),
            conflict=f"{clean_vaccine} was already recorded for animal {animal_id}"
            f" on {given.isoformat()}",
        )
        audit_now(store, actor, "vaccinate", "animal", animal_id, clean_vaccine)
    return get_vaccination(store, vaccination_id)


def vaccinations_due(
    store: Store,
    *,
    on_or_before: str,
    limit: int | None = 200,
    due_from: str | None = None,
) -> list[VaccinationDue]:
    """Latest vaccination per animal+vaccine whose booster is due.

    Only the most recent dose counts: an old due date superseded by a
    newer dose must not put the animal on the reminder list.
    """
    cutoff = parse_date(on_or_before, field="on or before").isoformat()
    floor = parse_date(due_from, field="due from").isoformat() if due_from else None
    if floor is not None and floor > cutoff:
        raise ValidationError("due from must not be after on or before")
    if limit is not None:
        require_limit(limit)
    return fetch_results(
        store,
        "WITH latest AS ("
        " SELECT animal_id, vaccine, MAX(administered_on) AS last_given"
        " FROM vaccinations GROUP BY animal_id, vaccine)"
        " SELECT v.id, v.animal_id, a.name AS animal_name, a.owner_id,"
        " o.full_name AS owner_name, o.email AS owner_email, v.vaccine, v.batch,"
        " v.administered_on, v.due_on, v.administered_by"
        " FROM vaccinations v"
        " JOIN latest ON latest.animal_id = v.animal_id AND latest.vaccine = v.vaccine"
        "   AND latest.last_given = v.administered_on"
        " JOIN animals a ON a.id = v.animal_id JOIN owners o ON o.id = a.owner_id"
        " WHERE v.due_on <= ? AND (? IS NULL OR v.due_on >= ?)"
        " ORDER BY v.due_on, a.name, v.id LIMIT ?",
        # LIMIT -1 is SQLite's "no limit": a report that lists every
        # overdue booster must not silently truncate at an arbitrary cap.
        (cutoff, floor, floor, -1 if limit is None else limit),
        convert=vaccination_due_from_row,
    )


def get_vaccination(store: Store, vaccination_id: int) -> Vaccination:
    require_positive_id(vaccination_id, field="vaccination id")
    return fetch_result(
        store,
        "SELECT id, animal_id, visit_id, vaccine, batch, administered_on, due_on,"
        " administered_by, created_at FROM vaccinations WHERE id = ?",
        (vaccination_id,),
        missing=f"vaccination {vaccination_id} does not exist",
        convert=vaccination_from_row,
    )
