"""Maintenance schedules: recurring service, calibration and tests.

One active schedule per asset and task type. The first due date is
named explicitly or derived from the last done date (or acquisition)
plus the interval; after that ``next_due_on`` derives in the
``maintenance_schedule_due`` view from the last done date and any
next-due override on the latest record, so the due date can never
drift from the acts recorded against it. Deactivating a schedule
keeps its history and frees the asset/task pair for a fresh one.
"""

from __future__ import annotations

from datetime import timedelta

from vetora.branches import branch_filter_id
from vetora.common import (
    audit_now,
    fetch_filtered,
    insert_created,
    mutation,
    now_iso,
    result_getter,
)
from vetora.equipment import TASK_TYPES, get_equipment_asset, require_asset_usable
from vetora.errors import InvalidStateError, ValidationError
from vetora.results_equipment import MaintenanceSchedule, schedule_from_row
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_date,
    require_bounded_int,
    require_choice,
    require_not_future,
)

SCHEDULE_SELECT = (
    "SELECT d.id, d.asset_id, d.asset_name, d.branch_id,"
    " br.code AS branch_code, d.category, d.asset_status, d.task_type,"
    " d.interval_days, d.first_due_on, d.last_done_on, d.next_due_on,"
    " d.active, d.notes, d.created_by, d.created_at"
    " FROM maintenance_schedule_due d JOIN branches br ON br.id = d.branch_id"
)

get_maintenance_schedule = result_getter(
    SCHEDULE_SELECT, "d", "maintenance schedule", schedule_from_row
)


def create_maintenance_schedule(
    store: Store,
    *,
    actor: str,
    asset_id: int,
    task_type: str,
    interval_days: int,
    first_due_on: str | None = None,
    last_done_on: str | None = None,
    notes: str | None = None,
) -> MaintenanceSchedule:
    with mutation(store, actor) as actor:
        require_choice(task_type, TASK_TYPES, field="task type")
        interval = require_bounded_int(
            interval_days, field="interval days", minimum=1, maximum=3650
        )
        clean_notes = optional_text(notes, field="notes", max_length=1000)
        if first_due_on is not None and last_done_on is not None:
            raise ValidationError(
                "give a first due date or a last done date, not both;"
                " with a last done date the next due derives from it"
            )
        asset = get_equipment_asset(store, asset_id)
        require_asset_usable(asset, what="maintenance schedules")
        acquired = parse_date(asset["acquired_on"], field="acquired on")
        last_done = None
        if last_done_on is not None:
            last_done = require_not_future(
                parse_date(last_done_on, field="last done on"), field="last done on"
            )
            if last_done < acquired:
                raise ValidationError("last done on must not be before the asset was acquired")
            first_due = last_done + timedelta(days=interval)
        elif first_due_on is not None:
            first_due = parse_date(first_due_on, field="first due on")
            if first_due < acquired:
                raise ValidationError("first due on must not be before the asset was acquired")
        else:
            first_due = acquired + timedelta(days=interval)
        schedule_id = insert_created(
            store,
            "INSERT INTO maintenance_schedules (asset_id, task_type, interval_days,"
            " first_due_on, last_done_on, notes, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                asset_id,
                task_type,
                interval,
                first_due.isoformat(),
                last_done.isoformat() if last_done else None,
                clean_notes,
                actor,
                now_iso(),
            ),
            actor=actor,
            entity="maintenance_schedule",
            detail=f"{task_type} every {interval} days for asset {asset_id}",
            conflict=(f"equipment asset {asset_id} already has an active {task_type} schedule"),
        )
    return get_maintenance_schedule(store, schedule_id)


def list_maintenance_schedules(
    store: Store,
    *,
    asset_id: int | None = None,
    branch: str | int | None = None,
    task_type: str | None = None,
    active_only: bool = False,
    limit: int = 200,
) -> list[MaintenanceSchedule]:
    require_choice(task_type, TASK_TYPES, field="task type", include_value=False)
    if asset_id is not None:
        get_equipment_asset(store, asset_id)
    return fetch_filtered(
        store,
        SCHEDULE_SELECT,
        {
            "asset_id": ("d.asset_id = :asset_id", asset_id),
            "branch_id": ("d.branch_id = :branch_id", branch_filter_id(store, branch)),
            "task_type": ("d.task_type = :task_type", task_type),
        },
        order="d.next_due_on, d.id",
        convert=schedule_from_row,
        limit=limit,
        extra_where=("d.active = 1",) if active_only else (),
    )


def deactivate_maintenance_schedule(
    store: Store, *, actor: str, schedule_id: int
) -> MaintenanceSchedule:
    with mutation(store, actor) as actor:
        schedule = get_maintenance_schedule(store, schedule_id)
        if not schedule["active"]:
            raise InvalidStateError(f"maintenance schedule {schedule_id} is already inactive")
        store.connection.execute(
            "UPDATE maintenance_schedules SET active = 0 WHERE id = ?", (schedule_id,)
        )
        audit_now(store, actor, "deactivate", "maintenance_schedule", schedule_id, "")
    return get_maintenance_schedule(store, schedule_id)
