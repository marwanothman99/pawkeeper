"""Fault reports: what broke, how badly, and when it was fixed.

A fault is reported by a staff member against a non-retired asset
and moves ``open -> in_progress -> resolved`` (resolving directly
from open is allowed; the work may already be done). Resolution
names who fixed it and how, and downtime derives from the reported
and resolved instants - an unresolved fault has an age, reported in
the fault summaries, not a downtime. A critical fault takes an
in-service asset out of service at report time; resolving the fault
does not return it, because returning kit to clinical use after a
critical fault needs a passing maintenance record.
"""

from __future__ import annotations

from vetora.branches import branch_filter_id
from vetora.common import audit_now, fetch_filtered, insert_audited, now_iso, result_getter
from vetora.equipment import (
    FAULT_SEVERITIES,
    FAULT_STATUSES,
    get_equipment_asset,
    require_asset_usable,
)
from vetora.errors import InvalidStateError, ValidationError
from vetora.registry import require_active_staff
from vetora.results_equipment import FaultReport, fault_from_row
from vetora.store import Store
from vetora.validation import (
    past_instant_or_now,
    require_actor,
    require_choice,
    require_text,
)

FAULT_SELECT = (
    "SELECT f.id, f.asset_id, a.name AS asset_name, a.branch_id,"
    " br.code AS branch_code, a.category, f.reported_by_staff_id,"
    " rs.full_name AS reported_by_name, f.reported_at, f.severity,"
    " f.description, f.status, f.resolved_by_staff_id,"
    " xs.full_name AS resolved_by_name, f.resolved_at, f.resolution,"
    " CASE WHEN f.resolved_at IS NULL THEN NULL ELSE"
    " CAST((julianday(f.resolved_at) - julianday(f.reported_at)) * 1440"
    " AS INTEGER) END AS downtime_minutes, f.created_by, f.created_at"
    " FROM fault_reports f JOIN equipment_assets a ON a.id = f.asset_id"
    " JOIN branches br ON br.id = a.branch_id"
    " JOIN staff rs ON rs.id = f.reported_by_staff_id"
    " LEFT JOIN staff xs ON xs.id = f.resolved_by_staff_id"
)

get_fault_report = result_getter(FAULT_SELECT, "f", "fault report", fault_from_row)


def report_fault(
    store: Store,
    *,
    actor: str,
    asset_id: int,
    reported_by_staff_id: int,
    severity: str,
    description: str,
    reported_at: str | None = None,
) -> FaultReport:
    actor = require_actor(actor)
    require_choice(severity, FAULT_SEVERITIES, field="severity")
    clean_description = require_text(description, field="description", max_length=1000)
    stamp = past_instant_or_now(reported_at, field="reported at")
    with store.transaction():
        asset = get_equipment_asset(store, asset_id)
        require_asset_usable(asset, what="fault reports")
        if stamp[:10] < asset["acquired_on"]:
            raise ValidationError("reported at must not be before the asset was acquired")
        require_active_staff(store, reported_by_staff_id)
        fault_id = insert_audited(
            store,
            "INSERT INTO fault_reports (asset_id, reported_by_staff_id, reported_at,"
            " severity, description, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (asset_id, reported_by_staff_id, stamp, severity, clean_description, actor, now_iso()),
            actor=actor,
            action="create",
            entity="fault_report",
            detail=f"{severity} fault on asset {asset_id}",
        )
        if severity == "critical" and asset["status"] == "in_service":
            store.connection.execute(
                "UPDATE equipment_assets SET status = 'out_of_service',"
                " status_reason = ? WHERE id = ?",
                (f"critical fault {fault_id}", asset_id),
            )
            audit_now(
                store,
                actor,
                "status",
                "equipment_asset",
                asset_id,
                f"in_service -> out_of_service (critical fault {fault_id})",
            )
    return get_fault_report(store, fault_id)


def list_fault_reports(
    store: Store,
    *,
    asset_id: int | None = None,
    branch: str | int | None = None,
    status: str | None = None,
    severity: str | None = None,
    limit: int = 200,
) -> list[FaultReport]:
    require_choice(status, FAULT_STATUSES, field="status", include_value=False)
    require_choice(severity, FAULT_SEVERITIES, field="severity", include_value=False)
    if asset_id is not None:
        get_equipment_asset(store, asset_id)
    return fetch_filtered(
        store,
        FAULT_SELECT,
        {
            "asset_id": ("f.asset_id = :asset_id", asset_id),
            "branch_id": ("a.branch_id = :branch_id", branch_filter_id(store, branch)),
            "status": ("f.status = :status", status),
            "severity": ("f.severity = :severity", severity),
        },
        order="f.reported_at DESC, f.id DESC",
        convert=fault_from_row,
        limit=limit,
    )


def start_fault(store: Store, *, actor: str, fault_id: int) -> FaultReport:
    actor = require_actor(actor)
    with store.transaction():
        fault = get_fault_report(store, fault_id)
        if fault["status"] != "open":
            raise InvalidStateError(f"fault report {fault_id} is {fault['status']}, not open")
        store.connection.execute(
            "UPDATE fault_reports SET status = 'in_progress' WHERE id = ?", (fault_id,)
        )
        audit_now(store, actor, "status", "fault_report", fault_id, "open -> in_progress")
    return get_fault_report(store, fault_id)


def resolve_fault(
    store: Store,
    *,
    actor: str,
    fault_id: int,
    resolved_by_staff_id: int,
    resolution: str,
    resolved_at: str | None = None,
) -> FaultReport:
    actor = require_actor(actor)
    clean_resolution = require_text(resolution, field="resolution", max_length=1000)
    stamp = past_instant_or_now(resolved_at, field="resolved at")
    with store.transaction():
        fault = get_fault_report(store, fault_id)
        if fault["status"] == "resolved":
            raise InvalidStateError(f"fault report {fault_id} is already resolved")
        if stamp < fault["reported_at"]:
            raise ValidationError("resolved at must not be before the fault was reported")
        require_active_staff(store, resolved_by_staff_id)
        store.connection.execute(
            "UPDATE fault_reports SET status = 'resolved', resolved_by_staff_id = ?,"
            " resolved_at = ?, resolution = ? WHERE id = ?",
            (resolved_by_staff_id, stamp, clean_resolution, fault_id),
        )
        audit_now(
            store, actor, "status", "fault_report", fault_id, f"{fault['status']} -> resolved"
        )
    return get_fault_report(store, fault_id)
