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
converters below - each built by ``pawkeeper.common.row_converter``
for its shape, naming any 0/1 columns to present as booleans - and
driven by ``fetch_result`` / ``fetch_results``. That factory holds
the one cast, because the SELECT list is the contract the shape
describes; no domain module carries its own row-dict copy.
"""

from __future__ import annotations

from typing import TypedDict

from pawkeeper.common import row_converter


class BranchCodeResult(TypedDict):
    """The branch code a branch-scoped result carries."""

    branch_code: str


class BranchResult(BranchCodeResult):
    """The branch a branch-scoped result belongs to."""

    branch_id: int


class CreatedResult(TypedDict):
    """The creation instant a record without an actor carries."""

    created_at: str


class AuditedResult(CreatedResult):
    """The actor and instant every audited record creation carries."""

    created_by: str


class NotesResult(TypedDict):
    """The free-text notes a record may carry."""

    notes: str | None


class DaysOverdueResult(TypedDict):
    """Whole days an overdue row sits past its due date."""

    days_overdue: int


class AnimalRefResult(TypedDict):
    """The animal reference an animal-scoped result names."""

    animal_id: int
    animal_name: str


class OwnerRefResult(TypedDict):
    """The owner reference an owner-scoped result names."""

    owner_id: int
    owner_name: str


class ActiveResult(TypedDict):
    """Whether a record is currently active."""

    active: bool


class StaffResult(TypedDict):
    """The staff member a staff-scoped result names."""

    staff_id: int
    staff_name: str


class DatedResult(TypedDict):
    """A result row naming the calendar date it describes."""

    date: str


PeriodResult = TypedDict(
    "PeriodResult",
    {"from": str, "to": str},
)
"""The inclusive date period a period report covers."""


class Owner(CreatedResult):
    id: int
    full_name: str
    email: str
    phone: str | None
    address: str | None


class Animal(CreatedResult, OwnerRefResult):
    id: int
    name: str
    species: str
    breed: str | None
    sex: str
    neutered: bool
    birth_date: str | None
    microchip: str | None
    weight_grams: int | None
    # Derived from the death record (any manner): animals
    # carry no stored status, so these can never disagree with it.
    deceased: bool
    deceased_at: str | None


class StaffMember(BranchResult, CreatedResult, ActiveResult):
    id: int
    full_name: str
    role: str
    email: str


class Room(BranchResult, CreatedResult):
    id: int
    name: str
    kind: str


class _AnimalResult(AnimalRefResult):
    """The animal reference every animal-scoped result starts with."""

    id: int


class _AnimalOwnerResult(_AnimalResult, OwnerRefResult):
    """An animal reference plus the owner contact columns."""

    owner_email: str


class AnimalOwnerBranchResult(BranchResult, AnimalRefResult, OwnerRefResult):
    """The animal, its owner and the branch a record belongs to.

    Home visits and euthanasia records present exactly this head:
    the animal with its species, the owner contact columns and the
    branch the work was dispatched from or performed at.
    """

    id: int
    species: str
    owner_email: str


class Appointment(_AnimalResult, BranchResult, CreatedResult):
    veterinarian_id: int
    veterinarian_name: str
    room_id: int
    room_name: str
    starts_at: str
    ends_at: str
    reason: str
    status: str


class WaitlistEntry(_AnimalResult, CreatedResult):
    veterinarian_id: int | None
    room_id: int | None
    earliest_at: str
    latest_at: str
    duration_minutes: int
    reason: str
    status: str
    appointment_id: int | None


class WaitlistExpiry(TypedDict):
    expired: int
    before: str


class WaitlistPromotion(TypedDict):
    entry: WaitlistEntry
    appointment: Appointment


class Visit(_AnimalResult, CreatedResult, NotesResult):
    owner_id: int
    veterinarian_id: int
    veterinarian_name: str
    appointment_id: int | None
    started_at: str
    ended_at: str | None
    status: str
    presenting_complaint: str
    weight_grams: int | None


class Diagnosis(CreatedResult):
    id: int
    visit_id: int
    code: str
    description: str
    severity: str
    status: str


class Treatment(CreatedResult):
    id: int
    visit_id: int
    kind: str
    description: str
    price_code: str | None
    quantity: int
    status: str
    performed_by: int | None
    performed_at: str | None


class VisitRecord(TypedDict):
    visit: Visit
    diagnoses: list[Diagnosis]
    treatments: list[Treatment]


class Vaccination(CreatedResult):
    id: int
    animal_id: int
    visit_id: int | None
    vaccine: str
    batch: str | None
    administered_on: str
    due_on: str
    administered_by: int


class VaccinationDue(_AnimalOwnerResult):
    vaccine: str
    batch: str | None
    administered_on: str
    due_on: str
    administered_by: int


class CarePlan(_AnimalOwnerResult, CreatedResult, NotesResult):
    kind: str
    name: str
    interval_days: int
    starts_on: str
    next_due_on: str
    ends_on: str | None
    status: str
    price_code: str | None


class CarePlanEvent(CreatedResult, NotesResult):
    id: int
    plan_id: int
    completed_on: str
    scheduled_on: str
    next_due_on: str | None
    occurrences_missed: int
    visit_id: int | None
    vaccination_id: int | None


class CarePlanCompletion(TypedDict):
    plan: CarePlan
    event: CarePlanEvent


owner_from_row = row_converter(Owner)
animal_from_row = row_converter(Animal, "neutered", "deceased")
staff_from_row = row_converter(StaffMember, "active")
room_from_row = row_converter(Room)
appointment_from_row = row_converter(Appointment)
waitlist_entry_from_row = row_converter(WaitlistEntry)
visit_from_row = row_converter(Visit)
diagnosis_from_row = row_converter(Diagnosis)
treatment_from_row = row_converter(Treatment)
vaccination_from_row = row_converter(Vaccination)
vaccination_due_from_row = row_converter(VaccinationDue)
care_plan_from_row = row_converter(CarePlan)
care_plan_event_from_row = row_converter(CarePlanEvent)
