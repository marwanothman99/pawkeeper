"""Reproduction: heat cycles and matings.

Only an intact female comes into season or is mated, and only an intact
male of her own species sires a litter - no override flag, because a
neutered or cross-species mating is a data error. A mating names one sire: a
registered male, or an external sire for insemination with outside
semen; natural service needs the male present. Insemination (ai,
frozen, thawed) is a veterinarian's work; natural service is
recorded by any active staff member. A mating outside a recorded
heat cycle is recorded, not refused - seasons go unrecorded - but
carries its ``heat_window`` (``in_heat``, ``near_heat`` within
seven days of a cycle, ``outside_heat``, ``no_heat_recorded``) so
the warning shows wherever it is read. An open cycle blocks any
later cycle until its end is recorded. Gestation is 63 days for
dogs, 65 for cats, a documented 60 for other species, and a
mating's estimated due date derives from it. Parents of known
birth date are at least 180 days old at mating, the female at most twelve
years, the male fifteen; unknown birth dates are not judged.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from vetora.common import audit_now, fetch_results, insert_row, now_iso, result_getter
from vetora.errors import ConflictError, ValidationError
from vetora.registry import get_animal, require_active_staff, require_active_veterinarian
from vetora.results_breeding import HeatCycle, Mating, heat_cycle_from_row, mating_from_row
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_date,
    parse_past_date,
    require_actor,
    require_choice,
    require_limit,
)

MATING_METHODS = ("natural", "ai", "frozen", "thawed")
GESTATION_DAYS = {"dog": 63, "cat": 65}
DEFAULT_GESTATION_DAYS = 60
MIN_PARENT_AGE_DAYS = 180
MAX_MOTHER_AGE_DAYS = 12 * 365
MAX_SIRE_AGE_DAYS = 15 * 365
MAX_HEAT_DAYS = 60

HEAT_CYCLE_SELECT = (
    "SELECT h.id, h.animal_id, a.name AS animal_name, a.species,"
    " h.started_on, h.ended_on, h.signs, h.recorded_by,"
    " s.full_name AS recorded_by_name, h.created_by, h.created_at"
    " FROM heat_cycles h JOIN animals a ON a.id = h.animal_id"
    " JOIN staff s ON s.id = h.recorded_by"
)
MATING_SELECT = (
    "SELECT m.id, m.female_id, f.name AS female_name, f.species,"
    " m.male_id, male.name AS male_name, m.external_sire, m.method,"
    " m.mated_on, m.performed_by, s.full_name AS performed_by_name,"
    " m.notes,"
    " CASE WHEN EXISTS (SELECT 1 FROM heat_cycles h"
    "   WHERE h.animal_id = m.female_id AND h.started_on <= m.mated_on"
    "   AND m.mated_on <= COALESCE(h.ended_on, date(h.started_on, '+21 days')))"
    "  THEN 'in_heat'"
    "  WHEN EXISTS (SELECT 1 FROM heat_cycles h"
    "   WHERE h.animal_id = m.female_id"
    "   AND date(h.started_on, '-7 days') <= m.mated_on"
    "   AND m.mated_on <= date(COALESCE(h.ended_on,"
    "     date(h.started_on, '+21 days')), '+7 days'))"
    "  THEN 'near_heat'"
    "  WHEN EXISTS (SELECT 1 FROM heat_cycles h"
    "   WHERE h.animal_id = m.female_id) THEN 'outside_heat'"
    "  ELSE 'no_heat_recorded' END AS heat_window,"
    " date(m.mated_on, '+' || CASE f.species WHEN 'dog' THEN 63"
    "  WHEN 'cat' THEN 65 ELSE 60 END || ' days') AS estimated_due_on,"
    " m.created_by, m.created_at"
    " FROM matings m JOIN animals f ON f.id = m.female_id"
    " LEFT JOIN animals male ON male.id = m.male_id"
    " JOIN staff s ON s.id = m.performed_by"
)


def gestation_days(species: str) -> int:
    """Gestation length in days: dog 63, cat 65, other species 60."""
    return GESTATION_DAYS.get(species, DEFAULT_GESTATION_DAYS)


def estimated_due(species: str, mated_on: date) -> date:
    """The due date a mating implies, one gestation after mating."""
    return mated_on + timedelta(days=gestation_days(species))


def require_intact_female(store: Store, animal_id: int, *, role: str) -> dict[str, Any]:
    """The female of a breeding record: female and not neutered."""
    animal = get_animal(store, animal_id)
    if animal["sex"] != "female":
        raise ValidationError(f"{role} {animal_id} is {animal['sex']}, not female")
    if animal["neutered"]:
        raise ValidationError(f"{role} {animal_id} is neutered and cannot breed")
    return dict(animal)


def require_parent_age(animal: dict[str, Any], on: date, *, role: str, maximum: int) -> None:
    """Age bounds for a parent of known birth date; unknown passes."""
    if animal["birth_date"] is None:
        return
    born = parse_date(str(animal["birth_date"]), field="birth date")
    age = (on - born).days
    if age < MIN_PARENT_AGE_DAYS:
        raise ValidationError(
            f"{role} {animal['id']} is {age} days old on {on.isoformat()}; "
            f"breeding parents must be at least {MIN_PARENT_AGE_DAYS} days old"
        )
    if age > maximum:
        raise ValidationError(
            f"{role} {animal['id']} is {age} days old on {on.isoformat()}; "
            f"the breeding age limit for a {role} is {maximum} days"
        )


def record_heat_cycle(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    started_on: str,
    recorded_by: int,
    ended_on: str | None = None,
    signs: str | None = None,
) -> HeatCycle:
    actor = require_actor(actor)
    started = parse_past_date(started_on, field="started on")
    ended = parse_past_date(ended_on, field="ended on") if ended_on else None
    if ended is not None and ended < started:
        raise ValidationError("ended on must not be before started on")
    if ended is not None and (ended - started).days > MAX_HEAT_DAYS:
        raise ValidationError(f"a heat cycle lasts at most {MAX_HEAT_DAYS} days")
    clean_signs = optional_text(signs, field="signs", max_length=500)
    with store.transaction():
        animal = require_intact_female(store, animal_id, role="animal")
        require_parent_age(animal, started, role="animal", maximum=MAX_MOTHER_AGE_DAYS)
        require_active_staff(store, recorded_by)
        clash = store.connection.execute(
            "SELECT id, started_on, ended_on FROM heat_cycles"
            " WHERE animal_id = ? AND started_on <= COALESCE(?, '9999-12-31')"
            " AND COALESCE(ended_on, '9999-12-31') >= ?"
            " ORDER BY started_on, id LIMIT 1",
            (animal_id, ended.isoformat() if ended else None, started.isoformat()),
        ).fetchone()
        if clash is not None:
            raise ConflictError(
                f"animal {animal_id} already has heat cycle {clash['id']}"
                f" from {clash['started_on']} to {clash['ended_on'] or 'open'}"
                " overlapping this cycle; seasons do not overlap and an"
                " open cycle must be ended before the next is recorded"
            )
        cycle_id = insert_row(
            store,
            "INSERT INTO heat_cycles (animal_id, started_on, ended_on, signs,"
            " recorded_by, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                animal_id,
                started.isoformat(),
                ended.isoformat() if ended else None,
                clean_signs,
                recorded_by,
                actor,
                now_iso(),
            ),
        )
        audit_now(store, actor, "record", "heat_cycle", cycle_id, started.isoformat())
    return get_heat_cycle(store, cycle_id)


get_heat_cycle = result_getter(
    HEAT_CYCLE_SELECT,
    where=" WHERE h.id = ?",
    id_field="heat cycle id",
    label="heat cycle",
    convert=heat_cycle_from_row,
)


def list_heat_cycles(
    store: Store, *, animal_id: int | None = None, limit: int = 200
) -> list[HeatCycle]:
    require_limit(limit)
    if animal_id is not None:
        get_animal(store, animal_id)
    return fetch_results(
        store,
        HEAT_CYCLE_SELECT + " WHERE (? IS NULL OR h.animal_id = ?)"
        " ORDER BY h.started_on, h.id LIMIT ?",
        (animal_id, animal_id, limit),
        convert=heat_cycle_from_row,
    )


def record_mating(
    store: Store,
    *,
    actor: str,
    female_id: int,
    method: str,
    mated_on: str,
    performed_by: int,
    male_id: int | None = None,
    external_sire: str | None = None,
    notes: str | None = None,
) -> Mating:
    actor = require_actor(actor)
    require_choice(method, MATING_METHODS, field="mating method")
    mated = parse_past_date(mated_on, field="mated on")
    clean_sire = optional_text(external_sire, field="external sire", max_length=120)
    clean_notes = optional_text(notes, field="notes", max_length=1000)
    if (male_id is None) == (clean_sire is None):
        raise ValidationError(
            "a mating names exactly one sire: --male-id for a registered"
            " male or --external-sire for outside semen, never both or neither"
        )
    if method == "natural" and male_id is None:
        raise ValidationError(
            "natural service needs the registered male present;"
            " an external sire is recorded with ai, frozen or thawed"
        )
    if male_id is not None and male_id == female_id:
        raise ValidationError("the sire cannot be the female herself")
    with store.transaction():
        female = require_intact_female(store, female_id, role="female")
        require_parent_age(female, mated, role="female", maximum=MAX_MOTHER_AGE_DAYS)
        if male_id is not None:
            male = get_animal(store, male_id)
            if male["sex"] != "male":
                raise ValidationError(
                    f"sire {male_id} is {male['sex']}, not male; " "only a male can sire a litter"
                )
            if male["neutered"]:
                raise ValidationError(f"sire {male_id} is neutered and cannot sire")
            if male["species"] != female["species"]:
                raise ValidationError(
                    f"sire {male_id} is a {male['species']} but female"
                    f" {female_id} is a {female['species']}; matings are"
                    " within one species"
                )
            require_parent_age(dict(male), mated, role="sire", maximum=MAX_SIRE_AGE_DAYS)
        if method == "natural":
            require_active_staff(store, performed_by)
        else:
            require_active_veterinarian(store, performed_by)
        mating_id = insert_row(
            store,
            "INSERT INTO matings (female_id, male_id, external_sire, method,"
            " mated_on, performed_by, notes, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                female_id,
                male_id,
                clean_sire,
                method,
                mated.isoformat(),
                performed_by,
                clean_notes,
                actor,
                now_iso(),
            ),
        )
        audit_now(store, actor, "record", "mating", mating_id, method)
    return get_mating(store, mating_id)


get_mating = result_getter(
    MATING_SELECT,
    where=" WHERE m.id = ?",
    id_field="mating id",
    label="mating",
    convert=mating_from_row,
)


def list_matings(
    store: Store,
    *,
    female_id: int | None = None,
    male_id: int | None = None,
    method: str | None = None,
    limit: int = 200,
) -> list[Mating]:
    require_choice(method, MATING_METHODS, field="mating method", include_value=False)
    require_limit(limit)
    for animal_id in (female_id, male_id):
        if animal_id is not None:
            get_animal(store, animal_id)
    return fetch_results(
        store,
        MATING_SELECT + " WHERE (? IS NULL OR m.female_id = ?)"
        " AND (? IS NULL OR m.male_id = ?) AND (? IS NULL OR m.method = ?)"
        " ORDER BY m.mated_on, m.id LIMIT ?",
        (female_id, female_id, male_id, male_id, method, method, limit),
        convert=mating_from_row,
    )
