"""Typed home visit result shapes; see ``vetora.results``.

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

from vetora.common import bool_fields
from vetora.money import format_cents


class HomeVisit(TypedDict):
    id: int
    animal_id: int
    animal_name: str
    species: str
    owner_id: int
    owner_name: str
    owner_email: str
    branch_id: int
    branch_code: str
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
    notes: str | None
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
    created_by: str
    created_at: str


class OverdueFollowUp(HomeVisit):
    """A completed visit whose follow-up date has arrived or passed."""

    days_overdue: int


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


class StaffWorkload(_WorkloadCounts):
    staff_id: int
    staff_name: str
    staff_role: str
    branch_id: int
    branch_code: str


class BranchWorkload(_WorkloadCounts):
    branch_id: int
    branch_code: str
    branch_name: str


def home_visit_from_row(row: sqlite3.Row) -> HomeVisit:
    result = bool_fields(row, "follow_up_required")
    fee = result["visit_fee_cents"]
    result["visit_fee"] = format_cents(int(fee)) if fee is not None else None
    return cast(HomeVisit, result)


def _workload_from_row(row: sqlite3.Row) -> dict[str, object]:
    result = dict(row)
    result["visit_fees"] = format_cents(int(result["visit_fees_cents"]))
    return result


def staff_workload_from_row(row: sqlite3.Row) -> StaffWorkload:
    return cast(StaffWorkload, _workload_from_row(row))


def branch_workload_from_row(row: sqlite3.Row) -> BranchWorkload:
    return cast(BranchWorkload, _workload_from_row(row))
