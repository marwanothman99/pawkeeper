"""Typed travel-certificate shapes; see ``pawkeeper.results``.

A certificate carries its derived ``effective_status`` beside the
stored one - an issued certificate whose travel date has passed
unused reads as ``expired`` - and ``days_to_travel`` counted from
today (UTC), negative once the travel date is behind it. The
readiness shape names every destination check, met or not, so a
draft's gaps are one payload rather than a first-failure error.
Summaries keep zero rows: every branch, and every destination
with a rule or a certificate, appears even with nothing counted.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import TypedDict, cast

from pawkeeper.common import bool_fields, row_converter
from pawkeeper.results import AuditedResult, BranchResult
from pawkeeper.validation import parse_date, utc_today


class TravelRule(TypedDict):
    id: int
    country: str
    rabies_required: bool
    rabies_min_days: int
    tapeworm_required: bool
    tapeworm_window_hours: int | None
    exam_window_hours: int
    notes: str | None
    created_by: str
    created_at: str
    updated_by: str
    updated_at: str


travel_rule_from_row: Callable[[sqlite3.Row], TravelRule] = row_converter(
    TravelRule, "rabies_required", "tapeworm_required"
)


class _DestinationResult(TypedDict):
    """The destination country a certificate or summary names."""

    destination_country: str


class TravelCertificate(AuditedResult, BranchResult, _DestinationResult):
    id: int
    animal_id: int
    animal_name: str
    owner_id: int
    owner_name: str
    travel_on: str
    status: str
    effective_status: str
    days_to_travel: int
    certificate_number: str | None
    microchip_number: str | None
    rabies_vaccination_id: int | None
    rabies_administered_on: str | None
    rabies_due_on: str | None
    clinical_exam_at: str | None
    clinical_exam_by: int | None
    clinical_exam_by_name: str | None
    tapeworm_treated_at: str | None
    tapeworm_treated_by: int | None
    tapeworm_treated_by_name: str | None
    issuing_vet_id: int | None
    issuing_vet_name: str | None
    issued_at: str | None
    used_at: str | None
    cancelled_at: str | None
    cancel_reason: str | None
    notes: str | None


def travel_certificate_from_row(row: sqlite3.Row) -> TravelCertificate:
    """One certificate row with its derived expiry presentation."""
    result = bool_fields(row)
    travel = parse_date(str(result["travel_on"]), field="travel on")
    result["days_to_travel"] = (travel - utc_today()).days
    expired = result["status"] == "issued" and result["days_to_travel"] < 0
    result["effective_status"] = "expired" if expired else result["status"]
    return cast(TravelCertificate, result)


class ReadinessCheck(TypedDict):
    code: str
    met: bool
    detail: str


class CertificateReadiness(_DestinationResult):
    certificate_id: int
    travel_on: str
    as_of: str
    ready: bool
    unmet: list[str]
    checks: list[ReadinessCheck]


class _CertificateCounts(TypedDict):
    certificates: int
    draft: int
    issued: int
    used: int
    cancelled: int
    expired: int
    upcoming_issued: int
    next_travel_on: str | None


class BranchTravelSummary(_CertificateCounts, BranchResult):
    """Certificate counts per branch, quiet branches at zero."""


class DestinationTravelSummary(_CertificateCounts, _DestinationResult):
    has_rule: bool


destination_summary_from_row: Callable[[sqlite3.Row], DestinationTravelSummary] = row_converter(
    DestinationTravelSummary, "has_rule"
)
branch_summary_from_row: Callable[[sqlite3.Row], BranchTravelSummary] = row_converter(
    BranchTravelSummary
)


class VetTravelSummary(_CertificateCounts):
    """Certificates one veterinarian has issued, quiet vets at zero."""

    staff_id: int
    staff_name: str


vet_summary_from_row: Callable[[sqlite3.Row], VetTravelSummary] = row_converter(VetTravelSummary)
