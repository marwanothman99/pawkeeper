"""Maintenance records: performed acts and what they do to the asset.

A record names its asset and, when it answers a schedule, that
schedule - whose task type it then inherits. Ad-hoc work names its
task type directly. Exactly one performer: a staff member or an
external provider. A calibration or safety test that does not fail
must name its certificate, and a next-due override belongs only to
a passing or conditional scheduled act, because a failure does not
push the next due date out.

The result moves the asset: ``fail`` takes it out of service until
a later ``pass`` returns it; ``conditional`` (passed with
conditions) advances the schedule but neither takes an in-service
asset out nor returns an out-of-service one. A passing or
conditional act advances its schedule's last done date - never
backwards, so backdating an older act cannot resurrect due work.
"""

from __future__ import annotations

from vetora.branches import branch_filter_id
from vetora.common import audit_now, fetch_filtered, insert_audited, now_iso, result_getter
from vetora.equipment import (
    RECORD_RESULTS,
    TASK_TYPES,
    get_equipment_asset,
    require_asset_usable,
)
from vetora.equipment_schedules import get_maintenance_schedule
from vetora.errors import ValidationError
from vetora.money import parse_cents, require_non_negative
from vetora.registry import require_active_staff
from vetora.results_equipment import MaintenanceRecord, record_from_row
from vetora.store import Store
from vetora.validation import (
    optional_period_bounds,
    optional_text,
    parse_date,
    past_instant_or_now,
    require_actor,
    require_choice,
)

RECORD_SELECT = (
    "SELECT r.id, r.asset_id, a.name AS asset_name, a.branch_id,"
    " br.code AS branch_code, a.category, r.schedule_id, r.task_type,"
    " r.performed_by_staff_id, s.full_name AS performed_by_name,"
    " r.external_provider, r.performed_at, r.result, r.cost_cents,"
    " r.certificate_reference, r.next_due_override, r.notes,"
    " r.created_by, r.created_at FROM maintenance_records r"
    " JOIN equipment_assets a ON a.id = r.asset_id"
    " JOIN branches br ON br.id = a.branch_id"
    " LEFT JOIN staff s ON s.id = r.performed_by_staff_id"
)

get_maintenance_record = result_getter(RECORD_SELECT, "r", "maintenance record", record_from_row)

_CERTIFICATE_TASKS = ("calibration", "safety_test")
_MAX_COST_CENTS = 100_000_000


def record_maintenance(
    store: Store,
    *,
    actor: str,
    asset_id: int,
    result: str,
    task_type: str | None = None,
    schedule_id: int | None = None,
    performed_by_staff_id: int | None = None,
    external_provider: str | None = None,
    performed_at: str | None = None,
    cost: str = "0",
    certificate_reference: str | None = None,
    next_due_override: str | None = None,
    notes: str | None = None,
) -> MaintenanceRecord:
    actor = require_actor(actor)
    require_choice(result, RECORD_RESULTS, field="result")
    require_choice(task_type, TASK_TYPES, field="task type", include_value=False)
    provider = optional_text(external_provider, field="external provider", max_length=160)
    if (performed_by_staff_id is None) == (provider is None):
        raise ValidationError("name exactly one performer: a staff member or an external provider")
    cost_cents = require_non_negative(parse_cents(cost, field="cost"), field="cost")
    if cost_cents > _MAX_COST_CENTS:
        raise ValidationError("cost must be at most 1000000.00")
    certificate = optional_text(
        certificate_reference, field="certificate reference", max_length=160
    )
    stamp = past_instant_or_now(performed_at, field="performed at")
    override = (
        parse_date(next_due_override, field="next due override") if next_due_override else None
    )
    if override is not None and result == "fail":
        raise ValidationError("a failed maintenance act carries no next due override")
    if override is not None and schedule_id is None:
        raise ValidationError("a next due override needs the schedule it overrides")
    if override is not None and override.isoformat() < stamp[:10]:
        raise ValidationError("next due override must not be before the performed date")
    with store.transaction():
        asset = get_equipment_asset(store, asset_id)
        require_asset_usable(asset, what="maintenance records")
        if stamp[:10] < asset["acquired_on"]:
            raise ValidationError("performed at must not be before the asset was acquired")
        if performed_by_staff_id is not None:
            require_active_staff(store, performed_by_staff_id)
        task = task_type
        if schedule_id is not None:
            schedule = get_maintenance_schedule(store, schedule_id)
            if schedule["asset_id"] != asset_id:
                raise ValidationError(
                    f"maintenance schedule {schedule_id} is for a different asset"
                )
            if not schedule["active"]:
                raise ValidationError(f"maintenance schedule {schedule_id} is inactive")
            if task is not None and task != schedule["task_type"]:
                raise ValidationError(
                    f"task type {task} does not match schedule {schedule_id}"
                    f" ({schedule['task_type']})"
                )
            task = schedule["task_type"]
        if task is None:
            raise ValidationError("name a task type, or the schedule this act answers")
        if task in _CERTIFICATE_TASKS and result != "fail" and certificate is None:
            raise ValidationError(f"a {result} {task} must name its certificate reference")
        record_id = insert_audited(
            store,
            "INSERT INTO maintenance_records (asset_id, schedule_id, task_type,"
            " performed_by_staff_id, external_provider, performed_at, result,"
            " cost_cents, certificate_reference, next_due_override, notes,"
            " created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                asset_id,
                schedule_id,
                task,
                performed_by_staff_id,
                provider,
                stamp,
                result,
                cost_cents,
                certificate,
                override.isoformat() if override else None,
                optional_text(notes, field="notes", max_length=1000),
                actor,
                now_iso(),
            ),
            actor=actor,
            action="create",
            entity="maintenance_record",
            detail=f"{task} {result} for asset {asset_id}",
        )
        if schedule_id is not None and result != "fail":
            store.connection.execute(
                "UPDATE maintenance_schedules SET last_done_on = ? WHERE id = ?"
                " AND (last_done_on IS NULL OR last_done_on < ?)",
                (stamp[:10], schedule_id, stamp[:10]),
            )
        new_status = None
        if result == "fail" and asset["status"] == "in_service":
            new_status = "out_of_service"
        elif result == "pass" and asset["status"] == "out_of_service":
            new_status = "in_service"
        if new_status is not None:
            reason = f"{task} failed on {stamp[:10]}" if result == "fail" else None
            store.connection.execute(
                "UPDATE equipment_assets SET status = ?, status_reason = ? WHERE id = ?",
                (new_status, reason, asset_id),
            )
            audit_now(
                store,
                actor,
                "status",
                "equipment_asset",
                asset_id,
                f"{asset['status']} -> {new_status} ({task} {result})",
            )
    return get_maintenance_record(store, record_id)


def list_maintenance_records(
    store: Store,
    *,
    asset_id: int | None = None,
    branch: str | int | None = None,
    task_type: str | None = None,
    result: str | None = None,
    schedule_id: int | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    limit: int = 200,
) -> list[MaintenanceRecord]:
    require_choice(task_type, TASK_TYPES, field="task type", include_value=False)
    require_choice(result, RECORD_RESULTS, field="result", include_value=False)
    if asset_id is not None:
        get_equipment_asset(store, asset_id)
    if schedule_id is not None:
        get_maintenance_schedule(store, schedule_id)
    start, end = optional_period_bounds(from_date, to_date)
    return fetch_filtered(
        store,
        RECORD_SELECT,
        {
            "asset_id": ("r.asset_id = :asset_id", asset_id),
            "branch_id": ("a.branch_id = :branch_id", branch_filter_id(store, branch)),
            "task_type": ("r.task_type = :task_type", task_type),
            "result": ("r.result = :result", result),
            "schedule_id": ("r.schedule_id = :schedule_id", schedule_id),
            "start": ("r.performed_at >= :start", start),
            "end": ("r.performed_at < :end", end),
        },
        order="r.performed_at DESC, r.id DESC",
        convert=record_from_row,
        limit=limit,
    )
