"""Typed rota/payroll reporting shapes; see ``pawkeeper.results``.

Keys mirror the shift and pay-rate SELECT lists plus the composites
the coverage, hours, timesheet and payroll-export reports present:
per-branch/day coverage with role counts, per-person rostered
minutes with overtime, and per-person payroll totals with exact
gross and missing-rate dates.
"""

from __future__ import annotations

from typing import TypedDict

from pawkeeper.common import row_converter
from pawkeeper.results import BranchCodeResult, DatedResult, PeriodResult, StaffResult


class ShiftRow(BranchCodeResult, StaffResult):
    """One shift as the rota reports read it."""

    branch_id: int
    role_on_shift: str
    starts_at: str
    ends_at: str
    status: str


class CoverageDay(BranchCodeResult, DatedResult):
    shifts: int
    staff_by_role: dict[str, int]
    minutes_by_role: dict[str, int]
    vet_covered_minutes: int
    vet_gap_minutes: int


class DayWithoutVet(BranchCodeResult, DatedResult):
    """A branch day with no veterinarian shift."""


class OperatingWindow(TypedDict):
    opens: str
    closes: str


class CoverageReport(PeriodResult):
    operating_window: OperatingWindow
    days: list[CoverageDay]
    days_without_vet: list[DayWithoutVet]
    total_vet_gap_minutes: int


class StaffHours(StaffResult):
    role: str
    shifts: int
    minutes: int
    branches: list[str]
    overtime_minutes: int


class _TotalsResult(TypedDict):
    total_minutes: int
    total_overtime_minutes: int


class StaffHoursReport(_TotalsResult):
    week_start: str
    overtime_threshold_minutes: int
    staff: list[StaffHours]


class PayRateRow(TypedDict):
    staff_id: int
    hourly_cents: int
    effective_from: str


class StaffPayrollTotal(StaffResult):
    minutes_by_kind: dict[str, int]
    total_minutes: int
    worked_minutes: int
    daily_overtime_minutes: int
    weekly_overtime_minutes: int
    overtime_minutes: int
    gross_cents: int | None
    gross: str | None
    missing_rate_dates: list[str]


class MissingRate(StaffResult):
    work_dates: list[str]


class TimesheetReport(_TotalsResult, BranchCodeResult):
    period_id: int
    starts_on: str
    ends_on: str
    status: str
    rounding: str
    complete: bool
    missing_rates: list[MissingRate]
    staff: list[StaffPayrollTotal]
    total_gross_cents: int | None


class TimesheetExport(_TotalsResult, BranchCodeResult):
    period_id: int
    status: str
    path: str
    rows: int
    total_gross_cents: int | None
    total_gross: str
    staff: list[StaffPayrollTotal]


shift_from_row = row_converter(ShiftRow)
pay_rate_from_row = row_converter(PayRateRow)
