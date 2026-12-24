"""Typed equipment and maintenance result shapes; see ``pawkeeper.results``.

Keys mirror the equipment SELECT lists plus the derived keys
presented beside them: storage-range and temperature tenths with
their exact degrees-C text twins, a record's formatted cost twin, a
fault's downtime in whole minutes (``None`` while unresolved - an
open fault's downtime is not known yet, only its age), a schedule's
derived ``next_due_on`` and the overdue/due/warranty day counts.
Summaries carry zero rows for every branch or category, so a quiet
site or category reads as zero rather than vanishing.
"""

from __future__ import annotations

import sqlite3
from typing import TypedDict, cast

from pawkeeper.common import bool_fields, row_converter
from pawkeeper.money import add_formatted_cents, format_cents
from pawkeeper.results import (
    AuditedResult,
    BranchResult,
    DaysOverdueResult,
    NotesResult,
)


def tenths_text(tenths: int | None) -> str | None:
    """Stored tenths as exact one-decimal degrees-C text, sign included."""
    if tenths is None:
        return None
    sign = "-" if tenths < 0 else ""
    return f"{sign}{abs(tenths) // 10}.{abs(tenths) % 10}"


class _AssetRef(BranchResult):
    asset_id: int
    asset_name: str
    category: str


class EquipmentAsset(BranchResult, AuditedResult, NotesResult):
    id: int
    room_id: int | None
    room_name: str | None
    name: str
    category: str
    manufacturer: str | None
    model: str | None
    serial_number: str | None
    acquired_on: str
    warranty_until: str | None
    status: str
    location: str | None
    storage_min_tenths: int | None
    storage_min_c: str | None
    storage_max_tenths: int | None
    storage_max_c: str | None
    status_reason: str | None
    retired_at: str | None


class MaintenanceSchedule(_AssetRef, AuditedResult, NotesResult):
    id: int
    asset_status: str
    task_type: str
    interval_days: int
    first_due_on: str
    last_done_on: str | None
    next_due_on: str
    active: bool


class MaintenanceRecord(_AssetRef, AuditedResult, NotesResult):
    id: int
    schedule_id: int | None
    task_type: str
    performed_by_staff_id: int | None
    performed_by_name: str | None
    external_provider: str | None
    performed_at: str
    result: str
    cost_cents: int
    cost: str
    certificate_reference: str | None
    next_due_override: str | None


class FaultReport(_AssetRef, AuditedResult):
    id: int
    reported_by_staff_id: int
    reported_by_name: str
    reported_at: str
    severity: str
    description: str
    status: str
    resolved_by_staff_id: int | None
    resolved_by_name: str | None
    resolved_at: str | None
    resolution: str | None
    downtime_minutes: int | None


class TemperatureLog(_AssetRef, AuditedResult, NotesResult):
    id: int
    recorded_by_staff_id: int
    recorded_by_name: str
    recorded_at: str
    temperature_tenths: int
    temperature_c: str
    storage_min_tenths: int
    storage_min_c: str
    storage_max_tenths: int
    storage_max_c: str
    in_range: bool
    excursion: bool


class EquipmentDetail(TypedDict):
    asset: EquipmentAsset
    schedules: list[MaintenanceSchedule]
    records: list[MaintenanceRecord]
    faults: list[FaultReport]
    temperature_logs: list[TemperatureLog]


class OverdueSchedule(MaintenanceSchedule, DaysOverdueResult):
    pass


class DueSchedule(MaintenanceSchedule):
    days_until_due: int


class WarrantyExpiring(EquipmentAsset):
    days_remaining: int


class _AssetCounts(TypedDict):
    assets: int
    in_service: int
    out_of_service: int
    retired: int
    open_faults: int
    critical_open_faults: int
    overdue_schedules: int


class AssetBranchSummary(_AssetCounts, BranchResult):
    pass


class AssetCategorySummary(_AssetCounts):
    category: str


class _FaultCounts(TypedDict):
    faults: int
    open: int
    in_progress: int
    resolved: int
    low: int
    medium: int
    high: int
    critical: int
    open_low: int
    open_medium: int
    open_high: int
    open_critical: int
    aged_0_1_days: int
    aged_2_7_days: int
    aged_8_30_days: int
    aged_over_30_days: int
    oldest_open_reported_at: str | None
    average_resolution_minutes: float | None
    total_downtime_minutes: int


class FaultBranchSummary(_FaultCounts, BranchResult):
    pass


class FaultCategorySummary(_FaultCounts):
    category: str


class _CostCounts(TypedDict):
    records: int
    pass_count: int
    fail_count: int
    conditional_count: int
    staff_records: int
    external_records: int
    total_cost_cents: int
    total_cost: str
    average_cost_cents: int | None
    average_cost: str | None


class MaintenanceCostBranchSummary(_CostCounts, BranchResult):
    pass


class MaintenanceCostCategorySummary(_CostCounts):
    category: str


class TemperatureSummary(_AssetRef):
    logs: int
    excursions: int
    excursion_percent: float | None
    min_tenths: int | None
    min_c: str | None
    max_tenths: int | None
    max_c: str | None
    average_tenths: float | None
    latest_recorded_at: str | None
    latest_temperature_c: str | None


def _with_range_text(row: dict[str, object]) -> dict[str, object]:
    row["storage_min_c"] = tenths_text(cast("int | None", row["storage_min_tenths"]))
    row["storage_max_c"] = tenths_text(cast("int | None", row["storage_max_tenths"]))
    return row


def asset_from_row(row: sqlite3.Row) -> EquipmentAsset:
    return cast(EquipmentAsset, _with_range_text(dict(row)))


def warranty_expiring_from_row(row: sqlite3.Row) -> WarrantyExpiring:
    return cast(WarrantyExpiring, asset_from_row(row))


schedule_from_row = row_converter(MaintenanceSchedule, "active")
overdue_schedule_from_row = row_converter(OverdueSchedule, "active")
due_schedule_from_row = row_converter(DueSchedule, "active")
fault_from_row = row_converter(FaultReport)
asset_branch_summary_from_row = row_converter(AssetBranchSummary)
asset_category_summary_from_row = row_converter(AssetCategorySummary)
fault_branch_summary_from_row = row_converter(FaultBranchSummary)
fault_category_summary_from_row = row_converter(FaultCategorySummary)


def record_from_row(row: sqlite3.Row) -> MaintenanceRecord:
    return cast(MaintenanceRecord, add_formatted_cents(dict(row), "cost_cents"))


def temperature_log_from_row(row: sqlite3.Row) -> TemperatureLog:
    result = _with_range_text(bool_fields(row, "in_range", "excursion"))
    result["temperature_c"] = tenths_text(cast(int, result["temperature_tenths"]))
    return cast(TemperatureLog, result)


def _cost_from_row(row: sqlite3.Row) -> dict[str, object]:
    result = add_formatted_cents(dict(row), "total_cost_cents")
    average = result["average_cost_cents"]
    result["average_cost"] = format_cents(int(average)) if average is not None else None
    return cast(dict[str, object], result)


def cost_branch_summary_from_row(row: sqlite3.Row) -> MaintenanceCostBranchSummary:
    return cast(MaintenanceCostBranchSummary, _cost_from_row(row))


def cost_category_summary_from_row(row: sqlite3.Row) -> MaintenanceCostCategorySummary:
    return cast(MaintenanceCostCategorySummary, _cost_from_row(row))


def temperature_summary_from_row(row: sqlite3.Row) -> TemperatureSummary:
    result = dict(row)
    result["min_c"] = tenths_text(cast("int | None", result["min_tenths"]))
    result["max_c"] = tenths_text(cast("int | None", result["max_tenths"]))
    latest = result.pop("latest_temperature_tenths")
    result["latest_temperature_c"] = tenths_text(cast("int | None", latest))
    logs = int(result["logs"])
    result["excursion_percent"] = (
        round(100.0 * int(result["excursions"]) / logs, 2) if logs else None
    )
    return cast(TemperatureSummary, result)
