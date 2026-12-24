"""Recurring care plans: schedule advance, missed counts, vaccination link."""

from __future__ import annotations

import pytest

from pawkeeper.care_plans import (
    care_plan_history,
    care_plans_due,
    change_care_plan_status,
    complete_care_plan,
    create_care_plan,
)
from pawkeeper.errors import InvalidStateError, ValidationError
from pawkeeper.store import Store
from pawkeeper.vaccinations import vaccinations_due
from tests.conftest import ACTOR


def test_plan_advances_without_drift_and_counts_missed(
    store: Store, clinic: dict[str, int]
) -> None:
    plan = create_care_plan(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        kind="checkup",
        name="senior check",
        interval_days=30,
        starts_on="2026-01-01",
    )
    assert plan["next_due_on"] == "2026-01-01"
    assert [row["id"] for row in care_plans_due(store, on_or_before="2026-01-01")] == [plan["id"]]
    # Completed 75 days late: Jan 31 and Mar 2 occurrences were skipped,
    # next due stays on the original 30-day grid (2026-04-01).
    result = complete_care_plan(
        store, actor=ACTOR, plan_id=int(plan["id"]), completed_on="2026-03-17"
    )
    assert result["event"]["occurrences_missed"] == 2
    assert result["plan"]["next_due_on"] == "2026-04-01"
    assert care_plans_due(store, on_or_before="2026-03-31") == []


def test_vaccination_plan_records_the_dose(store: Store, clinic: dict[str, int]) -> None:
    plan = create_care_plan(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        kind="vaccination",
        name="rabies",
        interval_days=365,
        starts_on="2026-01-05",
    )
    result = complete_care_plan(
        store,
        actor=ACTOR,
        plan_id=int(plan["id"]),
        completed_on="2026-01-05",
        administered_by=clinic["veterinarian_id"],
        batch="R-1",
    )
    assert result["event"]["vaccination_id"] is not None
    assert result["plan"]["next_due_on"] == "2027-01-05"
    due = vaccinations_due(store, on_or_before="2027-01-05")
    assert [row["vaccine"] for row in due] == ["rabies"]


def test_plan_ends_and_status_machine(store: Store, clinic: dict[str, int]) -> None:
    plan = create_care_plan(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        kind="treatment",
        name="physio",
        interval_days=7,
        starts_on="2026-01-01",
        ends_on="2026-01-20",
    )
    paused = change_care_plan_status(
        store, actor=ACTOR, plan_id=int(plan["id"]), new_status="paused"
    )
    assert paused["status"] == "paused"
    with pytest.raises(InvalidStateError, match="only active plans"):
        complete_care_plan(store, actor=ACTOR, plan_id=int(plan["id"]), completed_on="2026-01-01")
    change_care_plan_status(store, actor=ACTOR, plan_id=int(plan["id"]), new_status="active")
    result = complete_care_plan(
        store, actor=ACTOR, plan_id=int(plan["id"]), completed_on="2026-01-15"
    )
    # Next grid date 2026-01-22 is past the end date, so the plan completes.
    assert result["plan"]["status"] == "completed"
    assert result["event"]["next_due_on"] is None
    assert len(care_plan_history(store, plan_id=int(plan["id"]))) == 1
    with pytest.raises(InvalidStateError, match="it is final"):
        change_care_plan_status(store, actor=ACTOR, plan_id=int(plan["id"]), new_status="cancelled")


def test_plan_validation(store: Store, clinic: dict[str, int]) -> None:
    with pytest.raises(ValidationError, match="kind must be one of"):
        create_care_plan(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            kind="grooming",
            name="bath",
            interval_days=30,
            starts_on="2026-01-01",
        )
    with pytest.raises(ValidationError, match="ends on must not be before"):
        create_care_plan(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            kind="checkup",
            name="check",
            interval_days=30,
            starts_on="2026-02-01",
            ends_on="2026-01-01",
        )
