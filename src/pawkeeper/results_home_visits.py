"""Typed home visit result shapes; see ``pawkeeper.results``.

Keys mirror the home visit SELECT list plus the derived shapes
presented beside it: the formatted ``visit_fee`` twin of the stored
cents (null when no fee was quoted), an overdue follow-up's
``days_overdue``, and the per-staff and per-branch workload counts
with their formatted fee total. The visit converter presents the
outcome's 0/1 follow-up flag as a boolean - false until an outcome
exists - and derives the fee twin; workload converters derive theirs.
"""

from __future__ import annotations

import sqlite3
from typing import TypedDict, cast

from pawkeeper.common import bool_fields
from pawkeeper.money import add_formatted_cents, format_cents
from pawkeeper.results import (
    AnimalOwnerBranchResult,
    AuditedResult,
    BranchResult,
    DaysOverdueResult,
    NotesResult,
)


class HomeVisit(AnimalOwnerBranchResult, AuditedResult, NotesResult):
    staff_id: int
    staff_name: str
    staff_role: str
    reason: str
    visit_address: str
    address_notes: str | None
    scheduled_start: str
    scheduled_end: str
    status: str
    travel_distance_metres: int | None
    travel_minutes: int | None
    visit_fee_cents: int | None
    visit_fee: str | None
    departed_at: str | None
    arrived_at: str | None
    completed_at: str | None
    status_reason: str | None
    findings: str | None
    follow_up_required: bool
    follow_up_by: str | None
    outcome_recorded_by: int | None
    outcome_recorded_by_name: str | None
    outcome_recorded_at: str | None


class OverdueFollowUp(HomeVisit, DaysOverdueResult):
    """A completed visit whose follow-up date has arrived or passed."""


class _WorkloadCounts(TypedDict):
    visits: int
    scheduled: int
    en_route: int
    in_progress: int
    completed: int
    cancelled: int
    no_show: int
    travel_distance_metres: int
    travel_minutes: int
    visit_fees_cents: int
    visit_fees: str


class StaffWorkload(_WorkloadCounts, BranchResult):
    staff_id: int
    staff_name: str
    staff_role: str


class BranchWorkload(_WorkloadCounts, BranchResult):
    branch_name: str


def home_visit_from_row(row: sqlite3.Row) -> HomeVisit:
    result = bool_fields(row, "follow_up_required")
    fee = result["visit_fee_cents"]
    result["visit_fee"] = format_cents(int(fee)) if fee is not None else None
    return cast(HomeVisit, result)


def staff_workload_from_row(row: sqlite3.Row) -> StaffWorkload:
    return cast(StaffWorkload, add_formatted_cents(dict(row), "visit_fees_cents"))


def branch_workload_from_row(row: sqlite3.Row) -> BranchWorkload:
    return cast(BranchWorkload, add_formatted_cents(dict(row), "visit_fees_cents"))
