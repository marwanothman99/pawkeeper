"""Typed inpatient-hospitalisation result shapes; see ``vetora.results``.

Keys mirror the cage, admission, observation, fluid-order and
discharge-summary SELECT lists plus the derived shapes presented
beside them: an admission's whole-hour ``length_of_stay_hours`` (to
discharge, or to now while open), an overdue admission's
``days_overdue``, one branch/kind line of the ward census, an
observation's ``temperature_c`` beside its stored tenths, and a
fluid order's ``total_ml`` from rate and duration. Converters are
built by ``row_converter`` with the 0/1 columns named as booleans,
except where a shape derives a key.
"""

from __future__ import annotations

import sqlite3
from decimal import Decimal
from typing import TypedDict, cast

from vetora.common import bool_fields, now_iso, row_converter
from vetora.validation import format_decimal, parse_instant


class WardCage(TypedDict):
    id: int
    branch_id: int
    branch_code: str
    name: str
    kind: str
    capacity: int
    max_weight_grams: int | None
    active: bool
    created_by: str
    created_at: str


class Admission(TypedDict):
    id: int
    animal_id: int
    animal_name: str
    species: str
    cage_id: int
    cage_name: str
    cage_kind: str
    branch_id: int
    branch_code: str
    attending_vet_id: int
    attending_vet_name: str
    admitted_at: str
    discharged_at: str | None
    status: str
    reason: str
    diagnosis: str | None
    contagious: bool
    estimated_discharge_on: str | None
    outcome_reason: str | None
    length_of_stay_hours: int
    created_by: str
    created_at: str


class OverdueAdmission(Admission):
    """An open admission past its estimated discharge date."""

    days_overdue: int


class CensusRow(TypedDict):
    branch_code: str
    kind: str
    cages: int
    capacity: int
    occupied: int
    available: int
    critical: int


class ObservationChart(TypedDict):
    id: int
    admission_id: int
    recorded_at: str
    recorded_by: int
    recorded_by_name: str
    temperature_tenths: int | None
    temperature_c: str | None
    heart_rate: int | None
    respiratory_rate: int | None
    pain_score: int | None
    appetite: str | None
    mentation: str | None
    notes: str | None
    created_by: str
    created_at: str


class FluidOrder(TypedDict):
    id: int
    admission_id: int
    fluid_type: str
    rate_ml_per_hour: int
    starts_at: str
    ends_at: str | None
    status: str
    ordered_by: int
    ordered_by_name: str
    stopped_by: int | None
    stopped_at: str | None
    total_ml: float
    created_by: str
    created_at: str


class DischargeSummary(TypedDict):
    id: int
    admission_id: int
    summary: str
    medications: str | None
    follow_up_on: str | None
    discharged_by: int
    discharged_by_name: str
    created_by: str
    created_at: str


def observation_from_row(row: sqlite3.Row) -> ObservationChart:
    chart = bool_fields(row)
    tenths = chart["temperature_tenths"]
    chart["temperature_c"] = format_decimal(Decimal(int(tenths)) / 10) if tenths else None
    return cast(ObservationChart, chart)


def fluid_order_from_row(row: sqlite3.Row) -> FluidOrder:
    """A fluid order with its volume: rate over its actual duration.

    The duration ends at ``stopped_at`` once closed, else at the
    planned ``ends_at``, else at now - so an open-ended active order
    reports the volume given so far and a planned one its total.
    """
    order = bool_fields(row)
    start = parse_instant(str(order["starts_at"]), field="starts at")
    end_text = order["stopped_at"] or order["ends_at"] or now_iso()
    seconds = max(0.0, (parse_instant(str(end_text), field="ends at") - start).total_seconds())
    order["total_ml"] = round(int(order["rate_ml_per_hour"]) * seconds / 3600, 1)
    return cast(FluidOrder, order)


cage_from_row = row_converter(WardCage, "active")
admission_from_row = row_converter(Admission, "contagious")
census_from_row = row_converter(CensusRow)
summary_from_row = row_converter(DischargeSummary)
