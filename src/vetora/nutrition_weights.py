"""Weight entries: the append-only history behind nutrition plans.

Entries are never edited or deleted. A second entry for the same
animal on the same day supersedes the first for progress purposes
(the correction path), while both rows stay in the history. An entry
recorded without a plan attaches to the animal's active plan when
there is one; otherwise it is standalone history. The animal's
headline weight follows its newest entry, never a backdated one.
"""

from __future__ import annotations

from vetora.common import fetch_result, fetch_results, fetch_row, now_iso
from vetora.errors import InvalidStateError, ValidationError
from vetora.nutrition import ENTRY_SELECT, WEIGHT_SOURCES, get_nutrition_plan, weight_grams_bounded
from vetora.registry import get_animal
from vetora.results_nutrition import WeightEntry, weight_entry_from_row
from vetora.store import Store
from vetora.validation import (
    parse_date,
    require_actor,
    require_bounded_int,
    require_choice,
    require_limit,
    require_positive_id,
    utc_today,
)


def _resolve_entry_plan(
    store: Store, *, animal_id: int, plan_id: int | None, recorded_on: str
) -> int | None:
    if plan_id is None:
        row = store.connection.execute(
            "SELECT id FROM nutrition_plans WHERE animal_id = ? AND status = 'active'",
            (animal_id,),
        ).fetchone()
        return int(row[0]) if row else None
    plan = get_nutrition_plan(store, plan_id)
    if plan["animal_id"] != animal_id:
        raise ValidationError("nutrition plan is for a different animal")
    if plan["status"] in ("achieved", "cancelled"):
        raise InvalidStateError(f"nutrition plan {plan_id} is {plan['status']} and closed")
    if recorded_on < plan["starts_on"]:
        raise ValidationError("recorded on must not be before the plan starts")
    return plan_id


def record_weight(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    recorded_on: str,
    weight_grams: int,
    body_condition_score: int | None = None,
    source: str = "manual",
    plan_id: int | None = None,
    visit_id: int | None = None,
) -> WeightEntry:
    actor = require_actor(actor)
    require_choice(source, WEIGHT_SOURCES, field="source")
    weight = weight_grams_bounded(weight_grams, field="weight grams")
    if body_condition_score is not None:
        require_bounded_int(
            body_condition_score, field="body condition score", minimum=1, maximum=9
        )
    recorded = parse_date(recorded_on, field="recorded on")
    if recorded > utc_today():
        raise ValidationError("recorded on must not be in the future")
    if visit_id is not None and source != "visit":
        raise ValidationError("a visit id only applies to visit-sourced weights")
    if source == "visit" and visit_id is None:
        raise ValidationError("visit-sourced weights need a visit id")
    with store.transaction():
        get_animal(store, animal_id)
        if visit_id is not None:
            visit = fetch_row(
                store,
                "SELECT animal_id FROM visits WHERE id = ?",
                (visit_id,),
                missing=f"visit {visit_id} does not exist",
            )
            if int(visit["animal_id"]) != animal_id:
                raise ValidationError("visit is for a different animal")
        attached = _resolve_entry_plan(
            store, animal_id=animal_id, plan_id=plan_id, recorded_on=recorded.isoformat()
        )
        cursor = store.connection.execute(
            "INSERT INTO weight_entries (animal_id, plan_id, recorded_on,"
            " weight_grams, body_condition_score, recorded_by, source, visit_id,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                animal_id,
                attached,
                recorded.isoformat(),
                weight,
                body_condition_score,
                actor,
                source,
                visit_id,
                now_iso(),
            ),
        )
        entry_id = int(cursor.lastrowid or 0)
        # The animal's headline weight follows its newest entry; a
        # backdated entry is history and must not overwrite it.
        newest = store.connection.execute(
            "SELECT MAX(recorded_on) FROM weight_entries WHERE animal_id = ?",
            (animal_id,),
        ).fetchone()[0]
        if recorded.isoformat() >= str(newest):
            store.connection.execute(
                "UPDATE animals SET weight_grams = ? WHERE id = ?", (weight, animal_id)
            )
        store.audit(actor, "record", "weight_entry", entry_id, f"{weight}g", now_iso())
    return get_weight_entry(store, entry_id)


def get_weight_entry(store: Store, entry_id: int) -> WeightEntry:
    require_positive_id(entry_id, field="weight entry id")
    return fetch_result(
        store,
        ENTRY_SELECT + " WHERE w.id = ?",
        (entry_id,),
        missing=f"weight entry {entry_id} does not exist",
        convert=weight_entry_from_row,
    )


def list_weight_entries(
    store: Store,
    *,
    animal_id: int | None = None,
    plan_id: int | None = None,
    limit: int = 200,
) -> list[WeightEntry]:
    require_limit(limit)
    return fetch_results(
        store,
        ENTRY_SELECT + " WHERE (:animal IS NULL OR w.animal_id = :animal)"
        " AND (:plan IS NULL OR w.plan_id = :plan)"
        " ORDER BY w.recorded_on, w.id LIMIT :limit",
        {"animal": animal_id, "plan": plan_id, "limit": limit},
        convert=weight_entry_from_row,
    )
