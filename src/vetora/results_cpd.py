"""Typed staff-registration and CPD shapes; see ``vetora.results``.

Hours are stored as exact tenths and presented both ways: the
integer ``*_tenths`` the arithmetic uses and the decimal text a
person reads, derived in the converters below so no caller
re-derives it (or reaches for a float).
"""

from __future__ import annotations

import sqlite3
from decimal import Decimal
from typing import TypedDict, cast

from vetora.common import row_converter
from vetora.results import AuditedResult, BranchResult, DaysOverdueResult, StaffResult
from vetora.validation import format_decimal


class StaffRegistration(AuditedResult, BranchResult, StaffResult):
    id: int
    staff_role: str
    body: str
    registration_number: str
    registered_on: str
    renews_on: str
    status: str
    status_reason: str | None


class OverdueRegistration(StaffRegistration, DaysOverdueResult):
    """An active/lapsed registration past its renewal date."""


class ExpiringRegistration(StaffRegistration):
    days_until_renewal: int


class RegistrationBranchSummary(BranchResult):
    active: int
    lapsed: int
    suspended: int
    renewal_overdue: int


class CpdRecord(AuditedResult, BranchResult, StaffResult):
    id: int
    staff_role: str
    title: str
    provider: str
    completed_on: str
    hours_tenths: int
    hours: str
    category: str
    evidence_reference: str | None


class CpdRequirement(AuditedResult):
    id: int
    role: str
    year: int
    target_hours_tenths: int
    target_hours: str
    updated_by: str
    updated_at: str


class CpdStaffSummary(BranchResult, StaffResult):
    """One active staff member's CPD year against their role target."""

    role: str
    year: int
    records: int
    hours_tenths: int
    hours: str
    clinical_tenths: int
    management_tenths: int
    welfare_tenths: int
    other_tenths: int
    target_hours_tenths: int | None
    target_hours: str | None
    shortfall_tenths: int | None
    shortfall_hours: str | None
    meets_target: bool | None


class CpdCategorySummary(TypedDict):
    category: str
    year: int
    records: int
    staff: int
    hours_tenths: int
    hours: str


def _tenths_text(tenths: int | None) -> str | None:
    return None if tenths is None else format_decimal(Decimal(tenths) / 10)


registration_from_row = row_converter(StaffRegistration)
overdue_registration_from_row = row_converter(OverdueRegistration)
expiring_registration_from_row = row_converter(ExpiringRegistration)
registration_branch_summary_from_row = row_converter(RegistrationBranchSummary)


def cpd_record_from_row(row: sqlite3.Row) -> CpdRecord:
    result = dict(row)
    result["hours"] = _tenths_text(int(result["hours_tenths"]))
    return cast(CpdRecord, result)


def cpd_requirement_from_row(row: sqlite3.Row) -> CpdRequirement:
    result = dict(row)
    result["target_hours"] = _tenths_text(int(result["target_hours_tenths"]))
    return cast(CpdRequirement, result)


def cpd_staff_summary_from_row(row: sqlite3.Row) -> CpdStaffSummary:
    result = dict(row)
    result["hours"] = _tenths_text(int(result["hours_tenths"]))
    result["target_hours"] = _tenths_text(result["target_hours_tenths"])
    result["shortfall_hours"] = _tenths_text(result["shortfall_tenths"])
    result["meets_target"] = (
        None if result["shortfall_tenths"] is None else int(result["shortfall_tenths"]) == 0
    )
    return cast(CpdStaffSummary, result)


def cpd_category_summary_from_row(row: sqlite3.Row) -> CpdCategorySummary:
    result = dict(row)
    result["hours"] = _tenths_text(int(result["hours_tenths"]))
    return cast(CpdCategorySummary, result)
