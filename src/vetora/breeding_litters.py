"""Litters and neonatal records.

A litter is one birth event: the counts must add up (alive plus
stillborn equals total born, one to thirty), the mother is a female
of breeding age - neutered since the birth does not erase it, so a
litter, unlike a mating, does not demand she still be intact - and
a named mating must be hers and fall one gestation, give or take
three weeks, before the birth. The attending staff member is
active; whelping attendance is nursing work as much as veterinary.

A neonate is one recorded offspring of a litter. Recorded
neonates never outnumber the litter, stillborn neonates never
outnumber its stillborn, and the living statuses (alive, deceased,
sold, retained) never outnumber those born alive - the individual
records cannot contradict the litter counts they detail. Birth
weight, when weighed, is 1 to 10000 grams. A neonate may link the
animal record created for it; that animal must be the mother's
species, of the recorded sex when both are known, born on the
litter's day when its birth date is recorded, and not already
linked to another neonate or be a parent of the litter.
"""

from __future__ import annotations

from datetime import timedelta

from vetora.breeding import (
    MAX_MOTHER_AGE_DAYS,
    gestation_days,
    get_mating,
    require_parent_age,
)
from vetora.common import audit_now, fetch_results, insert_or_conflict, now_iso, result_getter
from vetora.errors import ConflictError, ValidationError
from vetora.registry import get_animal, require_active_staff
from vetora.results_breeding import Litter, Neonate, litter_from_row, neonate_from_row
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_date,
    parse_past_date,
    require_actor,
    require_bounded_int,
    require_choice,
    require_limit,
)

NEONATE_SEXES = ("female", "male", "unknown")
NEONATE_STATUSES = ("alive", "stillborn", "deceased", "sold", "retained")
LIVING_STATUSES = ("alive", "deceased", "sold", "retained")
MAX_LITTER_SIZE = 30
MAX_BIRTH_WEIGHT_GRAMS = 10000
GESTATION_TOLERANCE_DAYS = 21

LITTER_SELECT = (
    "SELECT l.id, l.mother_id, a.name AS mother_name, a.species,"
    " l.mating_id, l.born_on, l.total_born, l.born_alive, l.stillborn,"
    " l.complications, l.attended_by, s.full_name AS attended_by_name,"
    " (SELECT COUNT(*) FROM neonates n WHERE n.litter_id = l.id)"
    "  AS neonates_recorded,"
    " ROUND(100.0 * l.born_alive / l.total_born, 2) AS survival_percent,"
    " l.created_by, l.created_at"
    " FROM litters l JOIN animals a ON a.id = l.mother_id"
    " JOIN staff s ON s.id = l.attended_by"
)
NEONATE_SELECT = (
    "SELECT n.id, n.litter_id, n.animal_id, a.name AS animal_name,"
    " n.sex, n.birth_weight_grams, n.status, n.notes,"
    " n.created_by, n.created_at"
    " FROM neonates n LEFT JOIN animals a ON a.id = n.animal_id"
)


def record_litter(
    store: Store,
    *,
    actor: str,
    mother_id: int,
    born_on: str,
    total_born: int,
    born_alive: int,
    stillborn: int,
    attended_by: int,
    mating_id: int | None = None,
    complications: str | None = None,
) -> Litter:
    actor = require_actor(actor)
    born = parse_past_date(born_on, field="born on")
    require_bounded_int(total_born, field="total born", minimum=1, maximum=MAX_LITTER_SIZE)
    require_bounded_int(born_alive, field="born alive", minimum=0, maximum=MAX_LITTER_SIZE)
    require_bounded_int(stillborn, field="stillborn", minimum=0, maximum=MAX_LITTER_SIZE)
    if born_alive + stillborn != total_born:
        raise ValidationError(
            f"born alive {born_alive} plus stillborn {stillborn} does not"
            f" equal total born {total_born}"
        )
    clean_complications = optional_text(complications, field="complications", max_length=1000)
    with store.transaction():
        mother = get_animal(store, mother_id)
        if mother["sex"] != "female":
            raise ValidationError(
                f"mother {mother_id} is {mother['sex']}, not female; "
                "only a female whelps a litter"
            )
        require_parent_age(dict(mother), born, role="mother", maximum=MAX_MOTHER_AGE_DAYS)
        require_active_staff(store, attended_by)
        if mating_id is not None:
            mating = get_mating(store, mating_id)
            if mating["female_id"] != mother_id:
                raise ValidationError(
                    f"mating {mating_id} is for female {mating['female_id']},"
                    f" not mother {mother_id}"
                )
            mated = parse_date(mating["mated_on"], field="mated on")
            gestation = gestation_days(mother["species"])
            earliest = mated + timedelta(days=gestation - GESTATION_TOLERANCE_DAYS)
            latest = mated + timedelta(days=gestation + GESTATION_TOLERANCE_DAYS)
            if not earliest <= born <= latest:
                raise ValidationError(
                    f"born on {born.isoformat()} is outside the"
                    f" {earliest.isoformat()} to {latest.isoformat()} window"
                    f" a {mother['species']} gestation from the"
                    f" {mating['mated_on']} mating implies"
                )
            clash = store.connection.execute(
                "SELECT id FROM litters WHERE mating_id = ? ORDER BY id LIMIT 1",
                (mating_id,),
            ).fetchone()
            if clash is not None:
                raise ConflictError(
                    f"mating {mating_id} already produced litter {clash['id']};"
                    " one mating, one litter"
                )
        litter_id = insert_or_conflict(
            store,
            "INSERT INTO litters (mother_id, mating_id, born_on, total_born,"
            " born_alive, stillborn, complications, attended_by, created_by,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                mother_id,
                mating_id,
                born.isoformat(),
                total_born,
                born_alive,
                stillborn,
                clean_complications,
                attended_by,
                actor,
                now_iso(),
            ),
            conflict="litter counts do not add up",
        )
        audit_now(store, actor, "record", "litter", litter_id, f"{total_born} born")
    return get_litter(store, litter_id)


get_litter = result_getter(
    LITTER_SELECT,
    where=" WHERE l.id = ?",
    id_field="litter id",
    label="litter",
    convert=litter_from_row,
)


def list_litters(store: Store, *, mother_id: int | None = None, limit: int = 200) -> list[Litter]:
    require_limit(limit)
    if mother_id is not None:
        get_animal(store, mother_id)
    return fetch_results(
        store,
        LITTER_SELECT + " WHERE (? IS NULL OR l.mother_id = ?)" " ORDER BY l.born_on, l.id LIMIT ?",
        (mother_id, mother_id, limit),
        convert=litter_from_row,
    )


def add_neonate(
    store: Store,
    *,
    actor: str,
    litter_id: int,
    sex: str = "unknown",
    status: str = "alive",
    animal_id: int | None = None,
    birth_weight_grams: int | None = None,
    notes: str | None = None,
) -> Neonate:
    actor = require_actor(actor)
    require_choice(sex, NEONATE_SEXES, field="sex")
    require_choice(status, NEONATE_STATUSES, field="neonate status")
    if birth_weight_grams is not None:
        require_bounded_int(
            birth_weight_grams,
            field="birth weight grams",
            minimum=1,
            maximum=MAX_BIRTH_WEIGHT_GRAMS,
        )
    clean_notes = optional_text(notes, field="notes", max_length=1000)
    with store.transaction():
        litter = get_litter(store, litter_id)
        counts = store.connection.execute(
            "SELECT COUNT(*) AS recorded,"
            " SUM(status = 'stillborn') AS stillborn_recorded"
            " FROM neonates WHERE litter_id = ?",
            (litter_id,),
        ).fetchone()
        recorded = int(counts["recorded"])
        if recorded >= litter["total_born"]:
            raise ConflictError(
                f"litter {litter_id} already has {recorded} neonates recorded"
                f" of {litter['total_born']} born; no more can be added"
            )
        if status == "stillborn" and int(counts["stillborn_recorded"] or 0) >= litter["stillborn"]:
            raise ConflictError(
                f"litter {litter_id} had {litter['stillborn']} stillborn and"
                " that many are already recorded"
            )
        living_recorded = recorded - int(counts["stillborn_recorded"] or 0)
        if status in LIVING_STATUSES and living_recorded >= litter["born_alive"]:
            raise ConflictError(
                f"litter {litter_id} had {litter['born_alive']} born alive and"
                " that many living neonates are already recorded"
            )
        if animal_id is not None:
            _require_neonate_animal(store, litter, animal_id, sex)
        neonate_id = insert_or_conflict(
            store,
            "INSERT INTO neonates (litter_id, animal_id, sex,"
            " birth_weight_grams, status, notes, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                litter_id,
                animal_id,
                sex,
                birth_weight_grams,
                status,
                clean_notes,
                actor,
                now_iso(),
            ),
            conflict=f"animal {animal_id} is already recorded as a neonate",
        )
        audit_now(store, actor, "record", "neonate", neonate_id, status)
    return get_neonate(store, neonate_id)


def _require_neonate_animal(store: Store, litter: Litter, animal_id: int, sex: str) -> None:
    """The animal record created for a neonate must fit the litter."""
    animal = get_animal(store, animal_id)
    if animal_id == litter["mother_id"]:
        raise ValidationError("the mother cannot be recorded as her own neonate")
    if litter["mating_id"] is not None:
        mating = get_mating(store, litter["mating_id"])
        if animal_id == mating["male_id"]:
            raise ValidationError("the sire cannot be recorded as his own neonate")
    if animal["species"] != litter["species"]:
        raise ValidationError(
            f"animal {animal_id} is a {animal['species']} but the litter"
            f" is {litter['species']}; a neonate is its mother's species"
        )
    if sex != "unknown" and animal["sex"] not in ("unknown", sex):
        raise ValidationError(
            f"animal {animal_id} is recorded {animal['sex']} but the" f" neonate is recorded {sex}"
        )
    if animal["birth_date"] is not None and animal["birth_date"] != litter["born_on"]:
        raise ValidationError(
            f"animal {animal_id} was born {animal['birth_date']} but the"
            f" litter was born {litter['born_on']}"
        )


get_neonate = result_getter(
    NEONATE_SELECT,
    where=" WHERE n.id = ?",
    id_field="neonate id",
    label="neonate",
    convert=neonate_from_row,
)


def list_neonates(
    store: Store,
    *,
    litter_id: int,
    status: str | None = None,
    limit: int = 200,
) -> list[Neonate]:
    require_choice(status, NEONATE_STATUSES, field="neonate status", include_value=False)
    require_limit(limit)
    get_litter(store, litter_id)
    return fetch_results(
        store,
        NEONATE_SELECT + " WHERE n.litter_id = ?"
        " AND (? IS NULL OR n.status = ?) ORDER BY n.id LIMIT ?",
        (litter_id, status, status, limit),
        convert=neonate_from_row,
    )
