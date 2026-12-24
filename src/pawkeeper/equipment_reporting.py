"""Equipment reporting: due work, warranties and zero-row summaries.

Overdue means an active schedule on a non-retired asset whose
derived next due date sits before the as-of date (due today is due,
not overdue). The due list looks ahead a window and includes the
overdue, with negative days until due. Calibration due narrows the
due list to calibration of imaging and lab kit, the categories
whose readings other decisions trust. Summaries list every branch
or category with zeroes included; fault ageing buckets unresolved
faults by whole days since report at the as-of date, and cost
summaries bound records by performed date over an optional period.
"""

from __future__ import annotations

import json
from typing import cast

from pawkeeper.branches import branch_filter_id
from pawkeeper.common import fetch_limited
from pawkeeper.common_summaries import fetch_overdue
from pawkeeper.equipment import ASSET_CATEGORIES, ASSET_SELECT, TASK_TYPES, get_equipment_asset
from pawkeeper.equipment_faults import list_fault_reports
from pawkeeper.equipment_records import list_maintenance_records
from pawkeeper.equipment_schedules import SCHEDULE_SELECT, list_maintenance_schedules
from pawkeeper.equipment_temperature import list_temperature_logs
from pawkeeper.results_equipment import (
    DueSchedule,
    EquipmentDetail,
    OverdueSchedule,
    WarrantyExpiring,
    due_schedule_from_row,
    overdue_schedule_from_row,
    warranty_expiring_from_row,
)
from pawkeeper.store import Store
from pawkeeper.validation import (
    parse_as_of,
    require_bounded_int,
    require_choice,
)


def equipment_detail(store: Store, asset_id: int) -> EquipmentDetail:
    """One asset with its schedules and latest records, faults and logs."""
    return {
        "asset": get_equipment_asset(store, asset_id),
        "schedules": list_maintenance_schedules(store, asset_id=asset_id),
        "records": list_maintenance_records(store, asset_id=asset_id, limit=20),
        "faults": list_fault_reports(store, asset_id=asset_id, limit=20),
        "temperature_logs": list_temperature_logs(store, asset_id=asset_id, limit=20),
    }


def overdue_maintenance(
    store: Store,
    *,
    branch: str | int | None = None,
    task_type: str | None = None,
    category: str | None = None,
    as_of: str | None = None,
    limit: int = 200,
) -> list[OverdueSchedule]:
    """Active schedules past their derived due date, most overdue first."""
    require_choice(task_type, TASK_TYPES, field="task type", include_value=False)
    require_choice(category, ASSET_CATEGORIES, field="category", include_value=False)
    rows = fetch_overdue(
        store,
        SCHEDULE_SELECT + " WHERE d.active = 1 AND d.asset_status != 'retired'"
        " AND d.next_due_on < :today"
        " AND (:branch_id IS NULL OR d.branch_id = :branch_id)"
        " AND (:task_type IS NULL OR d.task_type = :task_type)"
        " AND (:category IS NULL OR d.category = :category)"
        " ORDER BY d.next_due_on, d.id",
        {
            "branch_id": branch_filter_id(store, branch),
            "task_type": task_type,
            "category": category,
        },
        overdue_schedule_from_row,
        as_of=as_of,
        limit=limit,
        due_field="next_due_on",
        field="next due on",
    )
    return cast(list[OverdueSchedule], rows)


def _due(
    store: Store,
    *,
    branch: str | int | None,
    task_type: str | None,
    categories: tuple[str, ...] | None,
    within_days: int,
    as_of: str | None,
    limit: int,
) -> list[DueSchedule]:
    within = require_bounded_int(within_days, field="within days", minimum=0, maximum=365)
    today = parse_as_of(as_of, limit=limit)
    return fetch_limited(
        store,
        "SELECT c.*, CAST(julianday(c.next_due_on) - julianday(:today) AS INTEGER)"  # noqa: S608
        " AS days_until_due FROM (" + SCHEDULE_SELECT + ") c"
        " WHERE c.active = 1 AND c.asset_status != 'retired'"
        " AND c.next_due_on <= date(:today, '+' || :within || ' days')"
        " AND (:branch_id IS NULL OR c.branch_id = :branch_id)"
        " AND (:task_type IS NULL OR c.task_type = :task_type)"
        " AND (:categories IS NULL OR c.category IN"
        "      (SELECT value FROM json_each(:categories)))"
        " ORDER BY c.next_due_on, c.id",
        {
            "today": today.isoformat(),
            "within": within,
            "branch_id": branch_filter_id(store, branch),
            "task_type": task_type,
            "categories": json.dumps(list(categories)) if categories else None,
        },
        due_schedule_from_row,
        limit,
    )


def due_maintenance(
    store: Store,
    *,
    branch: str | int | None = None,
    task_type: str | None = None,
    within_days: int = 30,
    as_of: str | None = None,
    limit: int = 200,
) -> list[DueSchedule]:
    """Schedules due within the window, overdue included, soonest first."""
    require_choice(task_type, TASK_TYPES, field="task type", include_value=False)
    return _due(
        store,
        branch=branch,
        task_type=task_type,
        categories=None,
        within_days=within_days,
        as_of=as_of,
        limit=limit,
    )


def calibration_due(
    store: Store,
    *,
    branch: str | int | None = None,
    within_days: int = 30,
    as_of: str | None = None,
    limit: int = 200,
) -> list[DueSchedule]:
    """Imaging and lab calibration due within the window, overdue included."""
    return _due(
        store,
        branch=branch,
        task_type="calibration",
        categories=("imaging", "lab"),
        within_days=within_days,
        as_of=as_of,
        limit=limit,
    )


def warranty_expiring(
    store: Store,
    *,
    branch: str | int | None = None,
    within_days: int = 90,
    as_of: str | None = None,
    limit: int = 200,
) -> list[WarrantyExpiring]:
    """Non-retired assets whose warranty ends within the window."""
    within = require_bounded_int(within_days, field="within days", minimum=0, maximum=3650)
    today = parse_as_of(as_of, limit=limit)
    return fetch_limited(
        store,
        "SELECT c.*, CAST(julianday(c.warranty_until) - julianday(:today) AS INTEGER)"  # noqa: S608
        " AS days_remaining FROM (" + ASSET_SELECT + ") c"
        " WHERE c.status != 'retired' AND c.warranty_until IS NOT NULL"
        " AND c.warranty_until >= :today"
        " AND c.warranty_until <= date(:today, '+' || :within || ' days')"
        " AND (:branch_id IS NULL OR c.branch_id = :branch_id)"
        " ORDER BY c.warranty_until, c.id",
        {
            "today": today.isoformat(),
            "within": within,
            "branch_id": branch_filter_id(store, branch),
        },
        warranty_expiring_from_row,
        limit,
    )
