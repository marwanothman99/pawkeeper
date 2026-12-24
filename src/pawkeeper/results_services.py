"""Typed boarding and grooming/daycare shapes; see ``pawkeeper.results``.

Keys mirror the kennel, stay, area, package, purchase and booking
SELECT lists plus the derived keys presented beside them: a
purchase's ``sessions_remaining`` and the occupancy peak figures.
The converters below are the Row boundary: they present
``isolation``/``active`` as bools and derive ``sessions_remaining``.
"""

from __future__ import annotations

import sqlite3
from typing import TypedDict, cast

from pawkeeper.common import row_converter
from pawkeeper.results import (
    ActiveResult,
    AnimalRefResult,
    AuditedResult,
    BranchCodeResult,
    BranchResult,
    CreatedResult,
    NotesResult,
)


class _CapacityPlace(BranchResult):
    """The branch place kennels and service areas both describe."""

    id: int
    name: str
    capacity: int
    max_weight_grams: int | None


class Kennel(_CapacityPlace, CreatedResult):
    isolation: bool


class ServiceArea(_CapacityPlace, CreatedResult, ActiveResult):
    kind: str


class _AnimalBooking(AnimalRefResult):
    """The animal reference stays and service bookings start with."""

    id: int
    species: str
    owner_id: int


class BoardingStay(_AnimalBooking, BranchResult, CreatedResult):
    kennel_id: int
    kennel_name: str
    starts_at: str
    ends_at: str
    status: str
    feeding_notes: str | None
    medication_notes: str | None
    checked_in_at: str | None
    checked_out_at: str | None


class ServicePackage(CreatedResult, ActiveResult):
    id: int
    code: str
    name: str
    kind: str
    sessions_total: int
    price_code: str | None
    validity_days: int


class PackagePurchase(AuditedResult, AnimalRefResult):
    id: int
    owner_id: int
    package_id: int
    package_code: str
    package_name: str
    kind: str
    sessions_total: int
    purchased_on: str
    expires_on: str
    sessions_used: int
    sessions_remaining: int
    status: str


class PackageExpiry(TypedDict):
    as_of: str
    expired: int
    purchase_ids: list[int]


class ServiceBooking(_AnimalBooking, BranchResult, AuditedResult, NotesResult):
    area_id: int
    area_name: str
    kind: str
    package_purchase_id: int | None
    starts_at: str
    ends_at: str
    status: str
    checked_in_at: str | None
    completed_at: str | None


class ServiceOccupancy(BranchCodeResult):
    area_id: int
    area_name: str
    kind: str
    capacity: int
    date: str
    bookings: int
    peak_concurrent: int
    utilisation_percent: float


kennel_from_row = row_converter(Kennel, "isolation")
boarding_stay_from_row = row_converter(BoardingStay)
service_area_from_row = row_converter(ServiceArea, "active")
service_package_from_row = row_converter(ServicePackage, "active")


def package_purchase_from_row(row: sqlite3.Row) -> PackagePurchase:
    purchase = dict(row)
    purchase["sessions_remaining"] = int(purchase["sessions_total"]) - int(
        purchase["sessions_used"]
    )
    return cast(PackagePurchase, purchase)


service_booking_from_row = row_converter(ServiceBooking)
