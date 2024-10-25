"""Typed result shapes for the registry, scheduling and clinical domains.

Domain functions return plain dicts at runtime - the CLI renders them
and ``--json`` serialises them unchanged - but each shape is declared
here as a ``TypedDict`` so callers, the CLI boundary and mypy strict
all see the exact keys and value types a getter returns. The keys
mirror the SELECT column lists in the domain modules one for one;
nullable columns are ``| None`` and 0/1 columns the domain presents
as booleans are ``bool``. Status, sex, role and kind fields stay
``str``: their allowed values are enforced by schema CHECK
constraints and the domain choice guards, not by the type.

Conversion from a SQLite row happens once, in the ``*_from_row``
converters below, driven by ``vetora.common.fetch_result`` /
``fetch_results``. That Row boundary is the one place a cast is
allowed, because the SELECT list is the contract the shape
describes; the converters also present 0/1 columns as booleans, so
no domain module carries its own row-dict or bool fix-up copy.
"""

from __future__ import annotations

import sqlite3
from typing import Any, TypedDict, cast


class Owner(TypedDict):
    id: int
    full_name: str
    email: str
    phone: str | None
    address: str | None
    created_at: str


class Animal(TypedDict):
    id: int
    owner_id: int
    owner_name: str
    name: str
    species: str
    breed: str | None
    sex: str
    neutered: bool
    birth_date: str | None
    microchip: str | None
    weight_grams: int | None
    created_at: str


class StaffMember(TypedDict):
    id: int
    branch_id: int
    branch_code: str
    full_name: str
    role: str
    email: str
    active: bool
    created_at: str


class Room(TypedDict):
    id: int
    branch_id: int
    branch_code: str
    name: str
    kind: str
    created_at: str


class Appointment(TypedDict):
    id: int
    animal_id: int
    animal_name: str
    veterinarian_id: int
    veterinarian_name: str
    room_id: int
    room_name: str
    branch_id: int
    branch_code: str
    starts_at: str
    ends_at: str
    reason: str
    status: str
    created_at: str


class WaitlistEntry(TypedDict):
    id: int
    animal_id: int
    animal_name: str
    veterinarian_id: int | None
    room_id: int | None
    earliest_at: str
    latest_at: str
    duration_minutes: int
    reason: str
    status: str
    appointment_id: int | None
    created_at: str


class WaitlistExpiry(TypedDict):
    expired: int
    before: str


class WaitlistPromotion(TypedDict):
    entry: WaitlistEntry
    appointment: Appointment


class Visit(TypedDict):
    id: int
    animal_id: int
    animal_name: str
    owner_id: int
    veterinarian_id: int
    veterinarian_name: str
    appointment_id: int | None
    started_at: str
    ended_at: str | None
    status: str
    presenting_complaint: str
    notes: str | None
    weight_grams: int | None
    created_at: str


class Diagnosis(TypedDict):
    id: int
    visit_id: int
    code: str
    description: str
    severity: str
    status: str
    created_at: str


class Treatment(TypedDict):
    id: int
    visit_id: int
    kind: str
    description: str
    price_code: str | None
    quantity: int
    status: str
    performed_by: int | None
    performed_at: str | None
    created_at: str


class VisitRecord(TypedDict):
    visit: Visit
    diagnoses: list[Diagnosis]
    treatments: list[Treatment]


class Vaccination(TypedDict):
    id: int
    animal_id: int
    visit_id: int | None
    vaccine: str
    batch: str | None
    administered_on: str
    due_on: str
    administered_by: int
    created_at: str


class VaccinationDue(TypedDict):
    id: int
    animal_id: int
    animal_name: str
    owner_id: int
    owner_name: str
    owner_email: str
    vaccine: str
    batch: str | None
    administered_on: str
    due_on: str
    administered_by: int


class CarePlan(TypedDict):
    id: int
    animal_id: int
    animal_name: str
    owner_id: int
    owner_name: str
    owner_email: str
    kind: str
    name: str
    interval_days: int
    starts_on: str
    next_due_on: str
    ends_on: str | None
    status: str
    price_code: str | None
    notes: str | None
    created_at: str


class CarePlanEvent(TypedDict):
    id: int
    plan_id: int
    completed_on: str
    scheduled_on: str
    next_due_on: str | None
    occurrences_missed: int
    visit_id: int | None
    vaccination_id: int | None
    notes: str | None
    created_at: str


class CarePlanCompletion(TypedDict):
    plan: CarePlan
    event: CarePlanEvent


def _row(row: sqlite3.Row, *bools: str) -> dict[str, Any]:
    result = dict(row)
    for field in bools:
        result[field] = bool(result[field])
    return result


def owner_from_row(row: sqlite3.Row) -> Owner:
    return cast(Owner, _row(row))


def animal_from_row(row: sqlite3.Row) -> Animal:
    return cast(Animal, _row(row, "neutered"))


def staff_from_row(row: sqlite3.Row) -> StaffMember:
    return cast(StaffMember, _row(row, "active"))


def room_from_row(row: sqlite3.Row) -> Room:
    return cast(Room, _row(row))


def appointment_from_row(row: sqlite3.Row) -> Appointment:
    return cast(Appointment, _row(row))


def waitlist_entry_from_row(row: sqlite3.Row) -> WaitlistEntry:
    return cast(WaitlistEntry, _row(row))


def visit_from_row(row: sqlite3.Row) -> Visit:
    return cast(Visit, _row(row))


def diagnosis_from_row(row: sqlite3.Row) -> Diagnosis:
    return cast(Diagnosis, _row(row))


def treatment_from_row(row: sqlite3.Row) -> Treatment:
    return cast(Treatment, _row(row))


def vaccination_from_row(row: sqlite3.Row) -> Vaccination:
    return cast(Vaccination, _row(row))


def vaccination_due_from_row(row: sqlite3.Row) -> VaccinationDue:
    return cast(VaccinationDue, _row(row))


def care_plan_from_row(row: sqlite3.Row) -> CarePlan:
    return cast(CarePlan, _row(row))


def care_plan_event_from_row(row: sqlite3.Row) -> CarePlanEvent:
    return cast(CarePlanEvent, _row(row))
