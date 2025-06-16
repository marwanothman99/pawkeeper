"""Pregnancy checks and the due-soon list.

A check is a veterinarian's examination of an intact female by
ultrasound, palpation, x-ray or hormone assay. It may name the
mating it follows - then the mating must be hers and the check
cannot predate it - or stand alone when the mating went unrecorded.
Only a pregnant result carries an estimated due date or a foetus
count: with a mating named, the due date derives from the mating
date and the species gestation (dog 63 days, cat 65, other species
a documented 60), and a supplied date that disagrees is refused
rather than silently replacing the derivation; without a mating,
the veterinarian's own estimate is recorded as given. A check
after the derived due date that still finds her pregnant is
refused - she has whelped, resorbed or been misdated, and the
record must say which through a litter or a fresh mating, not a
due date in the past.

The due-soon list is the latest check per animal when that check
found her pregnant, her due date falls within the window (overdue
pregnancies included, ``days_until_due`` negative), and no litter
of hers has been born since the check - a delivered pregnancy is
no longer due, however the check read.
"""

from __future__ import annotations

from datetime import timedelta
from typing import cast

from vetora.breeding import estimated_due, get_mating, require_intact_female
from vetora.common import audit_now, fetch_results, insert_row, now_iso, result_getter
from vetora.errors import ValidationError
from vetora.registry import get_animal, require_active_veterinarian
from vetora.results_breeding import (
    DuePregnancy,
    PregnancyCheck,
    pregnancy_check_from_row,
)
from vetora.store import Store
from vetora.validation import (
    parse_as_of,
    parse_date,
    parse_past_date,
    require_actor,
    require_bounded_int,
    require_choice,
    require_limit,
)

CHECK_METHODS = ("ultrasound", "palpation", "xray", "hormone")
CHECK_RESULTS = ("pregnant", "not_pregnant", "uncertain")
MAX_FOETUSES = 30
MAX_DUE_WINDOW_DAYS = 90

PREGNANCY_CHECK_SELECT = (
    "SELECT p.id, p.mating_id, p.animal_id, a.name AS animal_name,"
    " a.species, p.checked_on, p.method, p.result, p.estimated_due_on,"
    " p.foetus_count, p.checked_by, s.full_name AS checked_by_name,"
    " p.created_by, p.created_at"
    " FROM pregnancy_checks p JOIN animals a ON a.id = p.animal_id"
    " JOIN staff s ON s.id = p.checked_by"
)


def record_pregnancy_check(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    checked_on: str,
    method: str,
    result: str,
    checked_by: int,
    mating_id: int | None = None,
    estimated_due_on: str | None = None,
    foetus_count: int | None = None,
) -> PregnancyCheck:
    actor = require_actor(actor)
    require_choice(method, CHECK_METHODS, field="pregnancy check method")
    require_choice(result, CHECK_RESULTS, field="pregnancy check result")
    checked = parse_past_date(checked_on, field="checked on")
    supplied_due = (
        parse_date(estimated_due_on, field="estimated due on") if estimated_due_on else None
    )
    if foetus_count is not None:
        require_bounded_int(foetus_count, field="foetus count", minimum=1, maximum=MAX_FOETUSES)
    if result != "pregnant" and (supplied_due is not None or foetus_count is not None):
        raise ValidationError(
            "only a pregnant result carries an estimated due date or foetus count"
        )
    with store.transaction():
        animal = require_intact_female(store, animal_id, role="animal")
        require_active_veterinarian(store, checked_by)
        due = supplied_due
        if mating_id is not None:
            mating = get_mating(store, mating_id)
            if mating["female_id"] != animal_id:
                raise ValidationError(
                    f"mating {mating_id} is for female {mating['female_id']},"
                    f" not animal {animal_id}"
                )
            mated = parse_date(mating["mated_on"], field="mated on")
            if checked < mated:
                raise ValidationError(
                    f"checked on {checked.isoformat()} is before the mating"
                    f" on {mating['mated_on']}"
                )
            if result == "pregnant":
                derived = estimated_due(str(animal["species"]), mated)
                if supplied_due is not None and supplied_due != derived:
                    raise ValidationError(
                        f"estimated due on {supplied_due.isoformat()} disagrees"
                        f" with the {derived.isoformat()} the mating date and"
                        f" {animal['species']} gestation imply"
                    )
                due = derived
        if result == "pregnant" and due is not None and due <= checked:
            raise ValidationError(
                f"estimated due on {due.isoformat()} is not after the check"
                f" on {checked.isoformat()}; a pregnancy past its due date"
                " needs a litter record or a fresh mating, not this check"
            )
        check_id = insert_row(
            store,
            "INSERT INTO pregnancy_checks (mating_id, animal_id, checked_on,"
            " method, result, estimated_due_on, foetus_count, checked_by,"
            " created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                mating_id,
                animal_id,
                checked.isoformat(),
                method,
                result,
                due.isoformat() if due else None,
                foetus_count,
                checked_by,
                actor,
                now_iso(),
            ),
        )
        audit_now(store, actor, "record", "pregnancy_check", check_id, result)
    return get_pregnancy_check(store, check_id)


get_pregnancy_check = result_getter(
    PREGNANCY_CHECK_SELECT,
    where=" WHERE p.id = ?",
    id_field="pregnancy check id",
    label="pregnancy check",
    convert=pregnancy_check_from_row,
)


def list_pregnancy_checks(
    store: Store,
    *,
    animal_id: int | None = None,
    result: str | None = None,
    limit: int = 200,
) -> list[PregnancyCheck]:
    require_choice(result, CHECK_RESULTS, field="pregnancy check result", include_value=False)
    require_limit(limit)
    if animal_id is not None:
        get_animal(store, animal_id)
    return fetch_results(
        store,
        PREGNANCY_CHECK_SELECT + " WHERE (? IS NULL OR p.animal_id = ?)"
        " AND (? IS NULL OR p.result = ?) ORDER BY p.checked_on, p.id LIMIT ?",
        (animal_id, animal_id, result, result, limit),
        convert=pregnancy_check_from_row,
    )


def due_pregnancies(
    store: Store,
    *,
    as_of: str | None = None,
    within_days: int = 14,
    limit: int = 200,
) -> list[DuePregnancy]:
    """Pregnancies due within the window, most urgent first.

    The latest check per animal decides: a later not-pregnant or
    uncertain check, or a litter born since the pregnant check,
    takes her off the list. Overdue pregnancies stay on it with a
    negative ``days_until_due`` until one of those happens.
    """
    require_bounded_int(within_days, field="within days", minimum=0, maximum=MAX_DUE_WINDOW_DAYS)
    require_limit(limit)
    today = parse_as_of(as_of)
    horizon = today + timedelta(days=within_days)
    rows = fetch_results(
        store,
        PREGNANCY_CHECK_SELECT + " WHERE p.result = 'pregnant'"  # noqa: S608 - closed literal
        " AND p.estimated_due_on IS NOT NULL AND p.estimated_due_on <= ?"
        " AND NOT EXISTS (SELECT 1 FROM pregnancy_checks later"
        "   WHERE later.animal_id = p.animal_id"
        "   AND (later.checked_on, later.id) > (p.checked_on, p.id))"
        " AND NOT EXISTS (SELECT 1 FROM litters l"
        "   WHERE l.mother_id = p.animal_id AND l.born_on >= p.checked_on)"
        " ORDER BY p.estimated_due_on, p.id LIMIT ?",
        (horizon.isoformat(), limit),
        convert=pregnancy_check_from_row,
    )
    return [
        cast(
            DuePregnancy,
            {
                **row,
                "days_until_due": (
                    parse_date(str(row["estimated_due_on"]), field="estimated due on") - today
                ).days,
            },
        )
        for row in rows
    ]
