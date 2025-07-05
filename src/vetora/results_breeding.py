"""Typed reproduction result shapes; see ``vetora.results``.

Keys mirror the heat-cycle, mating, pregnancy-check, litter and
neonate SELECT lists plus the derived shapes presented beside them: a
mating's ``heat_window`` (whether it fell inside a recorded heat
cycle, near one, or outside every recorded cycle - a warning the
record carries, never a refusal), a due-soon check's
``days_until_due`` (negative once overdue), a litter's
``neonates_recorded`` and ``survival_percent``, and the per-animal
breeding summary's counts and rates. Converters are plain
``row_converter`` shapes; no column needs boolean presentation.
"""

from __future__ import annotations

from typing import TypedDict

from vetora.common import row_converter


class HeatCycle(TypedDict):
    id: int
    animal_id: int
    animal_name: str
    species: str
    started_on: str
    ended_on: str | None
    signs: str | None
    recorded_by: int
    recorded_by_name: str
    created_by: str
    created_at: str


class Mating(TypedDict):
    id: int
    female_id: int
    female_name: str
    species: str
    male_id: int | None
    male_name: str | None
    external_sire: str | None
    method: str
    mated_on: str
    performed_by: int
    performed_by_name: str
    notes: str | None
    heat_window: str
    estimated_due_on: str
    created_by: str
    created_at: str


class PregnancyCheck(TypedDict):
    id: int
    mating_id: int | None
    animal_id: int
    animal_name: str
    species: str
    checked_on: str
    method: str
    result: str
    estimated_due_on: str | None
    foetus_count: int | None
    checked_by: int
    checked_by_name: str
    created_by: str
    created_at: str


class DuePregnancy(PregnancyCheck):
    """A pregnant animal whose estimated due date is near or past."""

    days_until_due: int


class Litter(TypedDict):
    id: int
    mother_id: int
    mother_name: str
    species: str
    mating_id: int | None
    born_on: str
    total_born: int
    born_alive: int
    stillborn: int
    complications: str | None
    attended_by: int
    attended_by_name: str
    neonates_recorded: int
    survival_percent: float
    created_by: str
    created_at: str


class Neonate(TypedDict):
    id: int
    litter_id: int
    animal_id: int | None
    animal_name: str | None
    sex: str
    birth_weight_grams: int | None
    status: str
    notes: str | None
    created_by: str
    created_at: str


class BreedingSummary(TypedDict):
    animal_id: int
    animal_name: str
    species: str
    sex: str
    heat_cycles: int
    matings: int
    matings_checked: int
    matings_pregnant: int
    pregnancy_rate_percent: float | None
    litters: int
    total_born: int
    born_alive: int
    stillborn: int
    neonates_recorded: int
    average_litter_size: float | None
    survival_percent: float | None


heat_cycle_from_row = row_converter(HeatCycle)
mating_from_row = row_converter(Mating)
pregnancy_check_from_row = row_converter(PregnancyCheck)
litter_from_row = row_converter(Litter)
neonate_from_row = row_converter(Neonate)
summary_from_row = row_converter(BreedingSummary)
