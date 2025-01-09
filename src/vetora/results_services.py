"""Typed boarding and grooming/daycare shapes; see ``vetora.results``.

Keys mirror the kennel, stay, area, package, purchase and booking
SELECT lists plus the derived keys presented beside them: a
purchase's ``sessions_remaining`` and the occupancy peak figures.
The converters below are the Row boundary: they present
``isolation``/``active`` as bools and derive ``sessions_remaining``.
"""

from __future__ import annotations

import sqlite3
from typing import TypedDict, cast

from vetora.common import bool_fields


class _CapacityPlace(TypedDict):
    """The branch place kennels and service areas both describe."""

    id: int
    branch_id: int
    branch_code: str
    name: str
    capacity: int
    max_weight_grams: int | None


class Kennel(_CapacityPlace):
    isolation: bool
    created_at: str


class ServiceArea(_CapacityPlace):
    kind: str
    active: bool
    created_at: str


class _AnimalBooking(TypedDict):
    """The animal reference stays and service bookings start with."""

    id: int
    animal_id: int
    animal_name: str
    species: str
    owner_id: int


class BoardingStay(_AnimalBooking):
    kennel_id: int
    kennel_name: str
    branch_id: int
    branch_code: str
    starts_at: str
    ends_at: str
    status: str
    feeding_notes: str | None
    medication_notes: str | None
    checked_in_at: str | None
    checked_out_at: str | None
    created_at: str


class ServicePackage(TypedDict):
    id: int
    code: str
    name: str
    kind: str
    sessions_total: int
    price_code: str | None
    validity_days: int
    active: bool
    created_at: str


class PackagePurchase(TypedDict):
    id: int
    animal_id: int
    animal_name: str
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
    created_by: str
    created_at: str


class PackageExpiry(TypedDict):
    as_of: str
    expired: int
    purchase_ids: list[int]


class ServiceBooking(_AnimalBooking):
    area_id: int
    area_name: str
    kind: str
    branch_id: int
    branch_code: str
    package_purchase_id: int | None
    starts_at: str
    ends_at: str
    status: str
    notes: str | None
    created_by: str
    checked_in_at: str | None
    completed_at: str | None
    created_at: str


class ServiceOccupancy(TypedDict):
    area_id: int
    area_name: str
    kind: str
    capacity: int
    branch_code: str
    date: str
    bookings: int
    peak_concurrent: int
    utilisation_percent: float


def kennel_from_row(row: sqlite3.Row) -> Kennel:
    return cast(Kennel, bool_fields(row, "isolation"))


def boarding_stay_from_row(row: sqlite3.Row) -> BoardingStay:
    return cast(BoardingStay, dict(row))


def service_area_from_row(row: sqlite3.Row) -> ServiceArea:
    return cast(ServiceArea, bool_fields(row, "active"))


def service_package_from_row(row: sqlite3.Row) -> ServicePackage:
    return cast(ServicePackage, bool_fields(row, "active"))


def package_purchase_from_row(row: sqlite3.Row) -> PackagePurchase:
    purchase = dict(row)
    purchase["sessions_remaining"] = int(purchase["sessions_total"]) - int(
        purchase["sessions_used"]
    )
    return cast(PackagePurchase, purchase)


def service_booking_from_row(row: sqlite3.Row) -> ServiceBooking:
    return cast(ServiceBooking, dict(row))
