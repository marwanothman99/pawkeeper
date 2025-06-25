"""Reproduction: heat cycles, matings, pregnancy checks, litters."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    ACTOR,
    assert_export_only,
    database_at_schema,
    err_cli_as,
    ok_cli_as,
    ok_json_as,
    seed_cli_clinic,
    seed_legacy_owner,
    table_names,
)
from vetora.breeding import (
    gestation_days,
    list_heat_cycles,
    list_matings,
    record_heat_cycle,
    record_mating,
)
from vetora.breeding_litters import add_neonate, get_litter, list_litters, list_neonates
from vetora.breeding_litters import record_litter
from vetora.breeding_pregnancy import (
    due_pregnancies,
    list_pregnancy_checks,
    record_pregnancy_check,
)
from vetora.breeding_reporting import breeding_summary
from vetora.errors import ConflictError, NotFoundError, ValidationError
from vetora.health import health_report
from vetora.registry import create_animal
from vetora.results_breeding import (
    BreedingSummary,
    DuePregnancy,
    HeatCycle,
    Litter,
    Mating,
    Neonate,
    PregnancyCheck,
)
from vetora.store import Store


def animal(
    store: Store,
    clinic: dict[str, int],
    name: str,
    *,
    species: str = "dog",
    sex: str = "female",
    neutered: bool = False,
    birth_date: str | None = "2023-01-01",
) -> dict[str, Any]:
    return dict(
        create_animal(
            store,
            actor=ACTOR,
            owner_id=clinic["owner_id"],
            name=name,
            species=species,
            sex=sex,
            neutered=neutered,
            birth_date=birth_date,
        )
    )


def pair(
    store: Store, clinic: dict[str, int], *, species: str = "dog"
) -> tuple[dict[str, Any], dict[str, Any]]:
    female = animal(store, clinic, "Bella", species=species)
    male = animal(store, clinic, "Rex", species=species, sex="male", birth_date="2022-01-01")
    return female, male


def heat(store: Store, clinic: dict[str, int], animal_id: int, **kw: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": animal_id,
        "started_on": "2026-01-01",
        "ended_on": "2026-01-20",
        "recorded_by": clinic["nurse_id"],
        **kw,
    }
    return dict(record_heat_cycle(store, **values))


def mating(
    store: Store,
    clinic: dict[str, int],
    female_id: int,
    male_id: int | None,
    **kw: Any,
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "female_id": female_id,
        "male_id": male_id,
        "method": "natural",
        "mated_on": "2026-01-12",
        "performed_by": clinic["nurse_id"],
        **kw,
    }
    return dict(record_mating(store, **values))


def check(store: Store, clinic: dict[str, int], animal_id: int, **kw: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": animal_id,
        "checked_on": "2026-02-10",
        "method": "ultrasound",
        "result": "pregnant",
        "checked_by": clinic["veterinarian_id"],
        **kw,
    }
    return dict(record_pregnancy_check(store, **values))


def litter(store: Store, clinic: dict[str, int], mother_id: int, **kw: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "mother_id": mother_id,
        "born_on": "2026-03-16",
        "total_born": 4,
        "born_alive": 3,
        "stillborn": 1,
        "attended_by": clinic["nurse_id"],
        **kw,
    }
    return dict(record_litter(store, **values))


def test_heat_cycle_rules_and_overlap(store: Store, clinic: dict[str, int]) -> None:
    female, male = pair(store, clinic)
    cycle = heat(store, clinic, female["id"], signs="restless, flagging")
    assert cycle["animal_name"] == "Bella" and cycle["recorded_by_name"] == "Alan Turing"
    assert [c["id"] for c in list_heat_cycles(store, animal_id=female["id"])] == [1]
    with pytest.raises(ConflictError, match="overlapping"):
        heat(store, clinic, female["id"], started_on="2026-01-20", ended_on="2026-02-05")
    with pytest.raises(ConflictError, match="overlapping"):
        heat(store, clinic, female["id"], started_on="2025-12-20", ended_on="2026-01-01")
    second = heat(store, clinic, female["id"], started_on="2026-07-01", ended_on=None)
    assert second["ended_on"] is None
    # An open cycle blocks the next season until its end is recorded.
    with pytest.raises(ConflictError, match="open cycle"):
        heat(store, clinic, female["id"], started_on="2026-12-01", ended_on="2026-12-15")
    with pytest.raises(ValidationError, match="not female"):
        heat(store, clinic, male["id"], started_on="2026-03-01", ended_on="2026-03-20")
    with pytest.raises(ValidationError, match="neutered"):
        heat(store, clinic, clinic["animal_id"], started_on="2026-03-01", ended_on="2026-03-20")
    other, _ = pair(store, clinic)
    for overrides in (
        {"started_on": "2026-03-10", "ended_on": "2026-03-01"},
        {"started_on": "2026-01-01", "ended_on": "2026-04-01"},
        {"started_on": "2999-01-01", "ended_on": None},
    ):
        with pytest.raises(ValidationError):
            heat(store, clinic, other["id"], **overrides)
    with pytest.raises(NotFoundError, match="animal 99"):
        list_heat_cycles(store, animal_id=99)


def test_mating_sex_neutered_species_and_sire_rules(store: Store, clinic: dict[str, int]) -> None:
    female, male = pair(store, clinic)
    cat = animal(store, clinic, "Tom", species="cat", sex="male")
    spayed = animal(store, clinic, "Daisy", neutered=True)
    castrated = animal(store, clinic, "Rocky", sex="male", neutered=True)
    cases = (
        ({"female_id": male["id"], "male_id": male["id"]}, "herself|not female"),
        ({"female_id": spayed["id"], "male_id": male["id"]}, "neutered"),
        ({"female_id": female["id"], "male_id": female["id"]}, "herself"),
        ({"female_id": female["id"], "male_id": spayed["id"]}, "not male"),
        ({"female_id": female["id"], "male_id": castrated["id"]}, "neutered"),
        ({"female_id": female["id"], "male_id": cat["id"]}, "within one species"),
        (
            {"female_id": female["id"], "male_id": male["id"], "external_sire": "Duke"},
            "exactly one sire",
        ),
        ({"female_id": female["id"], "male_id": None}, "exactly one sire"),
        (
            {"female_id": female["id"], "male_id": None, "external_sire": "Duke"},
            "natural service needs",
        ),
        (
            {
                "female_id": female["id"],
                "male_id": None,
                "external_sire": "Duke",
                "method": "ai",
            },
            "not a veterinarian",
        ),
        ({"female_id": female["id"], "male_id": male["id"], "method": "telepathy"}, "method"),
    )
    for overrides, message in cases:
        values = {"female_id": female["id"], "male_id": male["id"], **overrides}
        with pytest.raises(ValidationError, match=message):
            mating(store, clinic, values.pop("female_id"), values.pop("male_id"), **values)
    # Insemination by a veterinarian, external or registered sire.
    ai = mating(
        store,
        clinic,
        female["id"],
        None,
        external_sire="Duke of North",
        method="frozen",
        performed_by=clinic["veterinarian_id"],
    )
    assert ai["male_name"] is None and ai["external_sire"] == "Duke of North"
    thawed = mating(
        store,
        clinic,
        female["id"],
        male["id"],
        method="thawed",
        mated_on="2026-01-13",
        performed_by=clinic["veterinarian_id"],
    )
    assert thawed["male_name"] == "Rex"
    assert [m["method"] for m in list_matings(store, female_id=female["id"])] == [
        "frozen",
        "thawed",
    ]
    assert len(list_matings(store, male_id=male["id"], method="thawed")) == 1
    with pytest.raises(ValidationError, match="mating method"):
        list_matings(store, method="telepathy")


def test_mating_heat_window_and_parent_age(store: Store, clinic: dict[str, int]) -> None:
    female, male = pair(store, clinic)
    assert mating(store, clinic, female["id"], male["id"])["heat_window"] == "no_heat_recorded"
    heat(store, clinic, female["id"])
    windows = {
        "2026-01-12": "in_heat",
        "2026-01-25": "near_heat",
        "2025-12-28": "near_heat",
        "2026-03-01": "outside_heat",
    }
    for mated_on, window in windows.items():
        # The first mating predates the cycle record; the window is
        # derived at read time, so it now reads in_heat too.
        record = mating(store, clinic, female["id"], male["id"], mated_on=mated_on)
        assert record["heat_window"] == window, mated_on
    young = animal(store, clinic, "Pippa", birth_date="2025-12-01")
    with pytest.raises(ValidationError, match="at least 180 days"):
        mating(store, clinic, young["id"], male["id"])
    old = animal(store, clinic, "Granny", birth_date="2010-01-01")
    with pytest.raises(ValidationError, match="age limit"):
        mating(store, clinic, old["id"], male["id"])
    young_sire = animal(store, clinic, "Junior", sex="male", birth_date="2025-12-01")
    with pytest.raises(ValidationError, match="sire .* at least 180"):
        mating(store, clinic, female["id"], young_sire["id"], mated_on="2026-02-01")
    unknown_age = animal(store, clinic, "Mystery", birth_date=None)
    assert mating(store, clinic, unknown_age["id"], male["id"])["female_name"] == "Mystery"


def test_pregnancy_due_date_math_per_species(store: Store, clinic: dict[str, int]) -> None:
    assert (gestation_days("dog"), gestation_days("cat"), gestation_days("rabbit")) == (
        63,
        65,
        60,
    )
    expected = {"dog": "2026-03-16", "cat": "2026-03-18", "rabbit": "2026-03-13"}
    for species, due_on in expected.items():
        female, male = pair(store, clinic, species=species)
        record = mating(store, clinic, female["id"], male["id"])
        assert record["estimated_due_on"] == due_on
        found = check(store, clinic, female["id"], mating_id=record["id"], foetus_count=3)
        assert found["estimated_due_on"] == due_on and found["foetus_count"] == 3
    # A supplied date agreeing with the derivation is accepted.
    female, male = pair(store, clinic)
    record = mating(store, clinic, female["id"], male["id"])
    agreed = check(
        store, clinic, female["id"], mating_id=record["id"], estimated_due_on="2026-03-16"
    )
    assert agreed["estimated_due_on"] == "2026-03-16"
    # Standalone: the veterinarian's own estimate stands.
    solo = animal(store, clinic, "Solo")
    standalone = check(store, clinic, solo["id"], estimated_due_on="2026-04-01")
    assert standalone["mating_id"] is None and standalone["estimated_due_on"] == "2026-04-01"
    no_estimate = check(store, clinic, solo["id"], checked_on="2026-02-11")
    assert no_estimate["estimated_due_on"] is None


def test_pregnancy_check_guards(store: Store, clinic: dict[str, int]) -> None:
    female, male = pair(store, clinic)
    other, _ = pair(store, clinic)
    record = mating(store, clinic, female["id"], male["id"])
    cases = (
        ({"mating_id": record["id"], "checked_on": "2026-01-11"}, "before the mating"),
        ({"mating_id": record["id"], "estimated_due_on": "2026-03-20"}, "disagrees"),
        ({"result": "not_pregnant", "foetus_count": 2}, "only a pregnant"),
        ({"result": "uncertain", "estimated_due_on": "2026-03-16"}, "only a pregnant"),
        ({"foetus_count": 0}, "foetus count"),
        ({"foetus_count": 31}, "foetus count"),
        ({"method": "guesswork"}, "method"),
        ({"result": "maybe"}, "result"),
        ({"checked_by": clinic["nurse_id"]}, "not a veterinarian"),
        ({"checked_on": "2026-03-20", "mating_id": record["id"]}, "past its due date"),
    )
    for overrides, message in cases:
        with pytest.raises(ValidationError, match=message):
            check(store, clinic, female["id"], **overrides)
    with pytest.raises(ValidationError, match="not animal"):
        check(store, clinic, other["id"], mating_id=record["id"])
    with pytest.raises(ValidationError, match="neutered"):
        check(store, clinic, clinic["animal_id"])
    negative = check(store, clinic, female["id"], mating_id=record["id"], result="not_pregnant")
    assert negative["estimated_due_on"] is None and negative["foetus_count"] is None
    assert [c["result"] for c in list_pregnancy_checks(store, animal_id=female["id"])] == [
        "not_pregnant"
    ]
    with pytest.raises(ValidationError, match="result"):
        list_pregnancy_checks(store, result="maybe")


def test_due_soon_window_overdue_and_removal(store: Store, clinic: dict[str, int]) -> None:
    female, male = pair(store, clinic)
    record = mating(store, clinic, female["id"], male["id"])
    check(store, clinic, female["id"], mating_id=record["id"])
    assert due_pregnancies(store, as_of="2026-02-20", within_days=14) == []
    soon = due_pregnancies(store, as_of="2026-03-10")
    assert len(soon) == 1 and soon[0]["days_until_due"] == 6
    overdue = due_pregnancies(store, as_of="2026-03-20")
    assert overdue[0]["days_until_due"] == -4
    with pytest.raises(ValidationError, match="within days"):
        due_pregnancies(store, within_days=91)
    # A litter born since the check takes her off the list.
    litter(store, clinic, female["id"], mating_id=record["id"])
    assert due_pregnancies(store, as_of="2026-03-20") == []
    # So does a later not-pregnant check.
    other, other_male = pair(store, clinic)
    other_mating = mating(store, clinic, other["id"], other_male["id"])
    check(store, clinic, other["id"], mating_id=other_mating["id"])
    assert len(due_pregnancies(store, as_of="2026-03-10")) == 1
    check(
        store,
        clinic,
        other["id"],
        mating_id=other_mating["id"],
        checked_on="2026-02-20",
        result="not_pregnant",
    )
    assert due_pregnancies(store, as_of="2026-03-10") == []


def test_litter_count_math_and_mating_window(store: Store, clinic: dict[str, int]) -> None:
    female, male = pair(store, clinic)
    record = mating(store, clinic, female["id"], male["id"])
    born = litter(store, clinic, female["id"], mating_id=record["id"], complications="one stuck")
    assert born["survival_percent"] == 75.0 and born["neonates_recorded"] == 0
    assert get_litter(store, born["id"])["mother_name"] == "Bella"
    with pytest.raises(ConflictError, match="one mating, one litter"):
        litter(store, clinic, female["id"], mating_id=record["id"], born_on="2026-03-17")
    for overrides, message in (
        ({"total_born": 5}, "does not equal"),
        ({"total_born": 0, "born_alive": 0, "stillborn": 0}, "total born"),
        ({"total_born": 31, "born_alive": 31, "stillborn": 0}, "total born"),
        ({"born_alive": -1, "stillborn": 5}, "born alive"),
        ({"born_on": "2026-01-20", "mating_id": record["id"]}, "outside the"),
        ({"born_on": "2026-06-01", "mating_id": record["id"]}, "outside the"),
    ):
        with pytest.raises(ValidationError, match=message):
            litter(store, clinic, female["id"], **overrides)
    other, _ = pair(store, clinic)
    with pytest.raises(ValidationError, match="not mother"):
        litter(store, clinic, other["id"], mating_id=record["id"])
    with pytest.raises(ValidationError, match="not female"):
        litter(store, clinic, male["id"])
    # Neutered since the birth does not erase a litter.
    historic = litter(store, clinic, clinic["animal_id"], born_on="2026-02-01")
    assert historic["mother_id"] == clinic["animal_id"]
    assert [row["id"] for row in list_litters(store, mother_id=female["id"])] == [born["id"]]
    with pytest.raises(NotFoundError, match="litter 99"):
        get_litter(store, 99)


def test_neonate_caps_weights_and_animal_link(store: Store, clinic: dict[str, int]) -> None:
    female, male = pair(store, clinic)
    record = mating(store, clinic, female["id"], male["id"])
    born = litter(store, clinic, female["id"], mating_id=record["id"])
    pup = animal(store, clinic, "Pup One", sex="female", birth_date="2026-03-16")
    first = add_neonate(
        store,
        actor=ACTOR,
        litter_id=born["id"],
        animal_id=pup["id"],
        sex="female",
        birth_weight_grams=320,
    )
    assert first["animal_name"] == "Pup One" and first["status"] == "alive"
    with pytest.raises(ConflictError, match="already recorded as a neonate"):
        add_neonate(store, actor=ACTOR, litter_id=born["id"], animal_id=pup["id"])
    add_neonate(store, actor=ACTOR, litter_id=born["id"], sex="male", status="sold")
    add_neonate(store, actor=ACTOR, litter_id=born["id"], status="retained")
    with pytest.raises(ConflictError, match="born alive"):
        add_neonate(store, actor=ACTOR, litter_id=born["id"], status="alive")
    add_neonate(store, actor=ACTOR, litter_id=born["id"], status="stillborn")
    with pytest.raises(ConflictError, match="already has 4 neonates"):
        add_neonate(store, actor=ACTOR, litter_id=born["id"], status="stillborn")
    assert len(list_neonates(store, litter_id=born["id"])) == 4
    assert len(list_neonates(store, litter_id=born["id"], status="stillborn")) == 1
    assert get_litter(store, born["id"])["neonates_recorded"] == 4
    fresh = litter(
        store, clinic, female["id"], born_on="2026-09-01", total_born=1, born_alive=1, stillborn=0
    )
    with pytest.raises(ConflictError, match="stillborn"):
        add_neonate(store, actor=ACTOR, litter_id=fresh["id"], status="stillborn")
    for overrides, message in (
        ({"birth_weight_grams": 0}, "birth weight"),
        ({"birth_weight_grams": 10001}, "birth weight"),
        ({"sex": "intersex"}, "sex"),
        ({"status": "flying"}, "status"),
        ({"animal_id": female["id"]}, "mother cannot"),
        ({"animal_id": male["id"]}, "sire cannot"),
    ):
        with pytest.raises(ValidationError, match=message):
            add_neonate(store, actor=ACTOR, litter_id=born["id"], **overrides)
    kitten = animal(store, clinic, "Kit", species="cat", birth_date="2026-03-16")
    with pytest.raises(ValidationError, match="mother's species"):
        add_neonate(store, actor=ACTOR, litter_id=fresh["id"], animal_id=kitten["id"])
    wrong_sex = animal(store, clinic, "Pup Two", sex="male", birth_date="2026-09-01")
    with pytest.raises(ValidationError, match="recorded male"):
        add_neonate(
            store, actor=ACTOR, litter_id=fresh["id"], animal_id=wrong_sex["id"], sex="female"
        )
    wrong_day = animal(store, clinic, "Pup Three", birth_date="2026-09-02")
    with pytest.raises(ValidationError, match="was born"):
        add_neonate(store, actor=ACTOR, litter_id=fresh["id"], animal_id=wrong_day["id"])


def test_breeding_summary_rates_and_survival(store: Store, clinic: dict[str, int]) -> None:
    female, male = pair(store, clinic)
    empty = breeding_summary(store, animal_id=female["id"])
    assert empty["pregnancy_rate_percent"] is None and empty["survival_percent"] is None
    assert empty["average_litter_size"] is None and empty["matings"] == 0
    heat(store, clinic, female["id"])
    first = mating(store, clinic, female["id"], male["id"])
    check(store, clinic, female["id"], mating_id=first["id"])
    litter(store, clinic, female["id"], mating_id=first["id"])
    second = mating(store, clinic, female["id"], male["id"], mated_on="2026-08-01")
    check(
        store,
        clinic,
        female["id"],
        mating_id=second["id"],
        checked_on="2026-09-01",
        result="not_pregnant",
    )
    mating(store, clinic, female["id"], male["id"], mated_on="2026-11-01")  # unchecked
    summary = breeding_summary(store, animal_id=female["id"])
    assert summary["heat_cycles"] == 1 and summary["matings"] == 3
    assert summary["matings_checked"] == 2 and summary["matings_pregnant"] == 1
    assert summary["pregnancy_rate_percent"] == 50.0
    assert summary["litters"] == 1 and summary["total_born"] == 4
    assert summary["born_alive"] == 3 and summary["stillborn"] == 1
    assert summary["average_litter_size"] == 4.0 and summary["survival_percent"] == 75.0
    sire = breeding_summary(store, animal_id=male["id"])
    assert sire["matings"] == 3 and sire["litters"] == 1
    assert sire["pregnancy_rate_percent"] == 50.0 and sire["survival_percent"] == 75.0
    with pytest.raises(NotFoundError, match="animal 99"):
        breeding_summary(store, animal_id=99)


def test_result_key_pins_export_and_health(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    female, male = pair(store, clinic)
    cycle = heat(store, clinic, female["id"])
    record = mating(store, clinic, female["id"], male["id"])
    found = check(store, clinic, female["id"], mating_id=record["id"])
    soon = due_pregnancies(store, as_of="2026-03-10")
    born = litter(store, clinic, female["id"], mating_id=record["id"])
    pup = add_neonate(store, actor=ACTOR, litter_id=born["id"], birth_weight_grams=300)
    summary = breeding_summary(store, animal_id=female["id"])
    assert set(cycle) == set(HeatCycle.__annotations__)
    assert set(record) == set(Mating.__annotations__)
    assert set(found) == set(PregnancyCheck.__annotations__)
    assert set(soon[0]) == set(DuePregnancy.__annotations__)
    assert set(born) == set(Litter.__annotations__)
    assert set(pup) == set(Neonate.__annotations__)
    assert set(summary) == set(BreedingSummary.__annotations__)
    assert_export_only(
        store,
        tmp_path,
        ("heat_cycles", "matings", "pregnancy_checks", "litters", "neonates"),
    )
    counts = health_report(store)["counts"]
    assert counts["heat_cycles"] == counts["matings"] == 1
    assert counts["pregnancy_checks"] == counts["litters"] == counts["neonates"] == 1


def test_breeding_cli_json_and_exit_codes(tmp_path: Path, capsys: Any) -> None:
    db = tmp_path / "clinic.db"
    seed_cli_clinic(db)
    ok_cli_as(
        db,
        ACTOR,
        "animal",
        "add",
        "--owner-id",
        "1",
        "--name",
        "Bella",
        "--species",
        "dog",
        "--sex",
        "female",
        "--birth-date",
        "2023-01-01",
    )
    ok_cli_as(
        db,
        ACTOR,
        "animal",
        "add",
        "--owner-id",
        "1",
        "--name",
        "Rex",
        "--species",
        "dog",
        "--sex",
        "male",
        "--birth-date",
        "2022-01-01",
    )
    cycle = ok_json_as(
        db,
        ACTOR,
        capsys,
        "heat-cycle",
        "record",
        "--animal-id",
        "2",
        "--started-on",
        "2026-01-01",
        "--ended-on",
        "2026-01-20",
        "--recorded-by",
        "1",
    )
    assert isinstance(cycle, dict) and cycle["animal_name"] == "Bella"
    record = ok_json_as(
        db,
        ACTOR,
        capsys,
        "mating",
        "record",
        "--female-id",
        "2",
        "--male-id",
        "3",
        "--method",
        "natural",
        "--mated-on",
        "2026-01-12",
        "--performed-by",
        "1",
    )
    assert isinstance(record, dict)
    assert record["heat_window"] == "in_heat" and record["estimated_due_on"] == "2026-03-16"
    found = ok_json_as(
        db,
        ACTOR,
        capsys,
        "pregnancy-check",
        "record",
        "--animal-id",
        "2",
        "--mating-id",
        "1",
        "--checked-on",
        "2026-02-10",
        "--method",
        "ultrasound",
        "--result",
        "pregnant",
        "--foetus-count",
        "4",
        "--checked-by",
        "1",
    )
    assert isinstance(found, dict) and found["estimated_due_on"] == "2026-03-16"
    due = ok_json_as(db, ACTOR, capsys, "pregnancy-check", "due", "--as-of", "2026-03-10")
    assert isinstance(due, list) and due[0]["days_until_due"] == 6
    born = ok_json_as(
        db,
        ACTOR,
        capsys,
        "litter",
        "record",
        "--mother-id",
        "2",
        "--mating-id",
        "1",
        "--born-on",
        "2026-03-16",
        "--total-born",
        "4",
        "--born-alive",
        "3",
        "--stillborn",
        "1",
        "--attended-by",
        "1",
    )
    assert isinstance(born, dict) and born["survival_percent"] == 75.0
    ok_cli_as(
        db,
        ACTOR,
        "neonate",
        "add",
        "--litter-id",
        "1",
        "--sex",
        "female",
        "--birth-weight-grams",
        "320",
    )
    shown = ok_json_as(db, ACTOR, capsys, "litter", "show", "1")
    assert isinstance(shown, dict) and shown["neonates_recorded"] == 1
    neonates = ok_json_as(db, ACTOR, capsys, "neonate", "list", "--litter-id", "1")
    assert isinstance(neonates, list) and neonates[0]["birth_weight_grams"] == 320
    summary = ok_json_as(db, ACTOR, capsys, "breeding", "summary", "--animal-id", "2")
    assert isinstance(summary, dict) and summary["pregnancy_rate_percent"] == 100.0
    assert json.loads(json.dumps(summary)) == summary
    code, err = err_cli_as(
        db,
        ACTOR,
        capsys,
        "mating",
        "record",
        "--female-id",
        "3",
        "--male-id",
        "3",
        "--method",
        "natural",
        "--mated-on",
        "2026-01-12",
        "--performed-by",
        "1",
    )
    assert code == 2 and "herself" in err
    code, err = err_cli_as(db, ACTOR, capsys, "litter", "show", "99")
    assert code == 1 and "does not exist" in err


def test_migration_31_upgrades_a_schema_30_database(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    connection = database_at_schema(path, 30)
    seed_legacy_owner(connection)
    with Store(path) as upgraded:
        assert upgraded.schema_version == 31
        breeding_tables = set("heat_cycles matings pregnancy_checks litters neonates".split())
        assert breeding_tables <= table_names(upgraded)
        owner = upgraded.connection.execute("SELECT full_name FROM owners WHERE id = 1").fetchone()
        assert owner[0] == "Ada"
        assert health_report(upgraded)["counts"]["litters"] == 0
