"""Parasite prevention: flea, tick, worm and heartworm cover.

One treatment is one product given on one day for one kind of
cover. The next dose falls one interval after administration: the
kind's default (flea, tick, heartworm and combined cover monthly,
worming quarterly) unless the product's own interval overrides it.
The same kind cannot be recorded twice on one day for one animal,
so a double dose cannot hide as two rows; different kinds on one
day are separate cover and record separately. Only the latest
treatment of each kind counts for the due list, like vaccination
boosters: cover renewed early must not reappear as overdue.
"""

from __future__ import annotations

from datetime import timedelta

from vetora.common import (
    audit_now,
    fetch_result,
    fetch_results,
    insert_or_conflict,
    now_iso,
    with_days_overdue,
)
from vetora.registry import get_animal
from vetora.results_wellness import (
    ParasiteDue,
    ParasiteTreatment,
    treatment_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_as_of,
    parse_past_or_today,
    require_actor,
    require_bounded_int,
    require_choice,
    require_limit,
    require_positive_id,
    require_text,
)
from vetora.wellness_enrolments import require_active_staff

PARASITE_KINDS = ("flea", "tick", "worm", "heartworm", "combined")
DEFAULT_INTERVAL_DAYS = {
    "flea": 30,
    "tick": 30,
    "worm": 90,
    "heartworm": 30,
    "combined": 30,
}

TREATMENT_SELECT = (
    "SELECT t.id, t.animal_id, a.name AS animal_name, t.product, t.kind,"
    " t.administered_on, t.next_due_on, t.administered_by,"
    " s.full_name AS administered_by_name, t.batch, t.created_by, t.created_at"
    " FROM parasite_treatments t JOIN animals a ON a.id = t.animal_id"
    " JOIN staff s ON s.id = t.administered_by"
)


def record_treatment(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    product: str,
    kind: str,
    administered_by: int,
    administered_on: str | None = None,
    interval_days: int | None = None,
    batch: str | None = None,
) -> ParasiteTreatment:
    actor = require_actor(actor)
    clean_product = require_text(product, field="product", max_length=120)
    require_choice(kind, PARASITE_KINDS, field="parasite kind")
    given = parse_past_or_today(administered_on, field="administered on")
    interval = (
        require_bounded_int(interval_days, field="interval days", minimum=1, maximum=3650)
        if interval_days is not None
        else DEFAULT_INTERVAL_DAYS[kind]
    )
    clean_batch = optional_text(batch, field="batch", max_length=64)
    due = given + timedelta(days=interval)
    with store.transaction():
        get_animal(store, animal_id)
        require_active_staff(store, administered_by)
        treatment_id = insert_or_conflict(
            store,
            "INSERT INTO parasite_treatments (animal_id, product, kind,"
            " administered_on, next_due_on, administered_by, batch,"
            " created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                animal_id,
                clean_product,
                kind,
                given.isoformat(),
                due.isoformat(),
                administered_by,
                clean_batch,
                actor,
                now_iso(),
            ),
            conflict=f"{kind} cover was already recorded for animal {animal_id}"
            f" on {given.isoformat()}",
        )
        audit_now(store, actor, "create", "parasite_treatment", treatment_id, clean_product)
    return get_treatment(store, treatment_id)


def get_treatment(store: Store, treatment_id: int) -> ParasiteTreatment:
    require_positive_id(treatment_id, field="parasite treatment id")
    return fetch_result(
        store,
        TREATMENT_SELECT + " WHERE t.id = ?",
        (treatment_id,),
        missing=f"parasite treatment {treatment_id} does not exist",
        convert=treatment_from_row,
    )


def list_treatments(
    store: Store,
    *,
    animal_id: int,
    kind: str | None = None,
    limit: int = 200,
) -> list[ParasiteTreatment]:
    require_choice(kind, PARASITE_KINDS, field="parasite kind", include_value=False)
    require_limit(limit)
    get_animal(store, animal_id)
    return fetch_results(
        store,
        TREATMENT_SELECT + " WHERE t.animal_id = :animal"
        " AND (:kind IS NULL OR t.kind = :kind)"
        " ORDER BY t.administered_on DESC, t.id DESC LIMIT :limit",
        {"animal": animal_id, "kind": kind, "limit": limit},
        convert=treatment_from_row,
    )


def treatments_due(
    store: Store, *, as_of: str | None = None, limit: int = 200
) -> list[ParasiteDue]:
    """Latest cover per animal and kind whose next dose has arrived."""
    require_limit(limit)
    today = parse_as_of(as_of)
    rows = fetch_results(
        store,
        "WITH latest AS ("
        " SELECT animal_id, kind, MAX(administered_on) AS last_given"
        " FROM parasite_treatments GROUP BY animal_id, kind)"
        + TREATMENT_SELECT
        + " JOIN latest ON latest.animal_id = t.animal_id"
        " AND latest.kind = t.kind AND latest.last_given = t.administered_on"
        " WHERE t.next_due_on <= ? ORDER BY t.next_due_on, t.id LIMIT ?",
        (today.isoformat(), limit),
        convert=treatment_from_row,
    )
    return with_days_overdue(rows, today, due_field="next_due_on", field="next due on")
