"""Typed result shapes pin the exact runtime payload keys.

The domain returns plain dicts; these assertions tie each dict's key
set to its declared ``TypedDict`` so a SELECT list and its shape
cannot drift apart silently, and JSON/text rendering is unchanged.
"""

from __future__ import annotations

import json

from tests.conftest import ACTOR, book_clinic_appointment

from vetora.care_plans import complete_care_plan, create_care_plan
from vetora.clinical import add_diagnosis, add_treatment, open_visit, visit_record
from vetora.registry import get_animal, get_owner, get_room, get_staff
from vetora.results import (
    Animal,
    Appointment,
    CarePlan,
    CarePlanEvent,
    Diagnosis,
    Owner,
    Room,
    StaffMember,
    Treatment,
    Vaccination,
    VaccinationDue,
    Visit,
    WaitlistEntry,
)
from vetora.store import Store
from vetora.vaccinations import record_vaccination, vaccinations_due
from vetora.waitlist import add_waitlist_entry


def test_registry_and_scheduling_result_keys(store: Store, clinic: dict[str, int]) -> None:
    assert set(get_owner(store, clinic["owner_id"])) == set(Owner.__annotations__)
    animal = get_animal(store, clinic["animal_id"])
    assert set(animal) == set(Animal.__annotations__)
    assert animal["neutered"] is True
    staff = get_staff(store, clinic["veterinarian_id"])
    assert set(staff) == set(StaffMember.__annotations__)
    assert staff["active"] is True
    assert set(get_room(store, clinic["room_id"])) == set(Room.__annotations__)
    appointment = book_clinic_appointment(store, clinic)
    assert set(appointment) == set(Appointment.__annotations__)
    entry = add_waitlist_entry(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        earliest_at="2026-01-06T09:00:00Z",
        latest_at="2026-01-06T17:00:00Z",
        reason="checkup",
    )
    assert set(entry) == set(WaitlistEntry.__annotations__)
    assert json.loads(json.dumps(appointment)) == appointment


def test_clinical_result_keys(store: Store, clinic: dict[str, int]) -> None:
    visit = open_visit(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=clinic["veterinarian_id"],
        started_at="2026-01-05T10:05:00Z",
        presenting_complaint="limp",
    )
    assert set(visit) == set(Visit.__annotations__)
    diagnosis = add_diagnosis(
        store, actor=ACTOR, visit_id=visit["id"], code="M25.5", description="joint pain"
    )
    assert set(diagnosis) == set(Diagnosis.__annotations__)
    treatment = add_treatment(
        store, actor=ACTOR, visit_id=visit["id"], kind="imaging", description="radiograph"
    )
    assert set(treatment) == set(Treatment.__annotations__)
    record = visit_record(store, visit["id"])
    assert set(record) == {"visit", "diagnoses", "treatments"}
    assert set(record["diagnoses"][0]) == set(Diagnosis.__annotations__)
    assert set(record["treatments"][0]) == set(Treatment.__annotations__)

    vaccination = record_vaccination(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        vaccine="rabies",
        administered_on="2026-01-05",
        interval_days=365,
        administered_by=clinic["veterinarian_id"],
    )
    assert set(vaccination) == set(Vaccination.__annotations__)
    due = vaccinations_due(store, on_or_before="2027-01-05")
    assert set(due[0]) == set(VaccinationDue.__annotations__)

    plan = create_care_plan(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        kind="checkup",
        name="senior check",
        interval_days=30,
        starts_on="2026-01-01",
    )
    assert set(plan) == set(CarePlan.__annotations__)
    completion = complete_care_plan(
        store, actor=ACTOR, plan_id=plan["id"], completed_on="2026-01-01"
    )
    assert set(completion) == {"plan", "event"}
    assert set(completion["event"]) == set(CarePlanEvent.__annotations__)
