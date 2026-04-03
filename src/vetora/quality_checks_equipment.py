"""Data-quality checks over equipment and facilities maintenance.

These are the safety leftovers a practice accumulates: safety tests
and calibrations past due, critical faults still open, a failed act
whose asset somehow reads in service again, cold-chain excursions
nobody has answered. Assets carry no link to appointments except
through their room, so the out-of-service check names assets whose
room still has future bookings - the honest version of "kit down,
diary full".
"""

from __future__ import annotations

from vetora.quality_types import CheckSpec, branch_check

CHECKS: tuple[CheckSpec, ...] = (
    branch_check(
        "equipment_safety_test_overdue",
        "error",
        "maintenance_schedule",
        "Active safety-test schedules past their due date",
        "SELECT d.id AS entity_id,"
        " 'safety test for ' || d.asset_name || ' due ' || d.next_due_on"
        " || ' is overdue' AS detail, d.branch_id AS branch_id"
        " FROM maintenance_schedule_due d"
        " WHERE d.active = 1 AND d.asset_status != 'retired'"
        " AND d.task_type = 'safety_test' AND d.next_due_on < :today",
        branch_column="d.branch_id",
        order="d.id",
    ),
    branch_check(
        "equipment_calibration_overdue",
        "warning",
        "maintenance_schedule",
        "Imaging/lab calibration schedules past their due date",
        "SELECT d.id AS entity_id,"
        " 'calibration for ' || d.asset_name || ' due ' || d.next_due_on"
        " || ' is overdue' AS detail, d.branch_id AS branch_id"
        " FROM maintenance_schedule_due d"
        " WHERE d.active = 1 AND d.asset_status != 'retired'"
        " AND d.task_type = 'calibration'"
        " AND d.category IN ('imaging', 'lab')"
        " AND d.next_due_on < :today",
        branch_column="d.branch_id",
        order="d.id",
    ),
    branch_check(
        "equipment_open_critical_fault",
        "error",
        "fault_report",
        "Critical equipment faults still unresolved",
        "SELECT f.id AS entity_id,"
        " 'critical fault on ' || a.name || ' open since ' || f.reported_at"
        " AS detail, a.branch_id AS branch_id FROM fault_reports f"
        " JOIN equipment_assets a ON a.id = f.asset_id"
        " WHERE f.severity = 'critical' AND f.status != 'resolved'",
        branch_column="a.branch_id",
        order="f.id",
    ),
    branch_check(
        "equipment_failed_but_in_service",
        "error",
        "equipment_asset",
        "Assets in service whose latest maintenance record failed",
        "SELECT a.id AS entity_id,"
        " a.name || ' is in service after a failed maintenance record'"
        " AS detail, a.branch_id AS branch_id FROM equipment_assets a"
        " WHERE a.status = 'in_service'"
        " AND (SELECT r.result FROM maintenance_records r"
        "      WHERE r.asset_id = a.id"
        "      ORDER BY r.performed_at DESC, r.id DESC LIMIT 1) = 'fail'",
        branch_column="a.branch_id",
        order="a.id",
    ),
    branch_check(
        "equipment_retired_open_fault",
        "error",
        "fault_report",
        "Open faults on retired equipment assets",
        "SELECT f.id AS entity_id,"
        " 'fault open on retired asset ' || a.name AS detail,"
        " a.branch_id AS branch_id FROM fault_reports f"
        " JOIN equipment_assets a ON a.id = f.asset_id"
        " WHERE a.status = 'retired' AND f.status != 'resolved'",
        branch_column="a.branch_id",
        order="f.id",
    ),
    branch_check(
        "equipment_active_schedule_on_retired",
        "warning",
        "maintenance_schedule",
        "Active maintenance schedules on retired assets",
        "SELECT d.id AS entity_id,"
        " d.task_type || ' schedule still active on retired ' || d.asset_name"
        " AS detail, d.branch_id AS branch_id"
        " FROM maintenance_schedule_due d"
        " WHERE d.active = 1 AND d.asset_status = 'retired'",
        branch_column="d.branch_id",
        order="d.id",
    ),
    branch_check(
        "equipment_temperature_excursion_recent",
        "warning",
        "temperature_log",
        "Cold-chain excursions in the last seven days",
        "SELECT t.id AS entity_id,"
        " a.name || ' logged ' || t.temperature_tenths || ' tenths C at '"
        " || t.recorded_at || ', outside its storage range' AS detail,"
        " a.branch_id AS branch_id FROM temperature_logs t"
        " JOIN equipment_assets a ON a.id = t.asset_id"
        " WHERE t.temperature_tenths NOT BETWEEN t.storage_min_tenths"
        " AND t.storage_max_tenths"
        " AND t.recorded_at >= date(:today, '-7 days') || 'T00:00:00Z'"
        " AND t.recorded_at <= :now",
        branch_column="a.branch_id",
        order="t.id",
    ),
    branch_check(
        "equipment_warranty_expired_in_service",
        "info",
        "equipment_asset",
        "In-service assets whose warranty has expired",
        "SELECT a.id AS entity_id,"
        " a.name || ' warranty expired ' || a.warranty_until AS detail,"
        " a.branch_id AS branch_id FROM equipment_assets a"
        " WHERE a.status = 'in_service' AND a.warranty_until IS NOT NULL"
        " AND a.warranty_until < :today",
        branch_column="a.branch_id",
        order="a.id",
    ),
    branch_check(
        "equipment_out_of_service_room_booked",
        "warning",
        "equipment_asset",
        "Out-of-service assets whose room has future bookings",
        "SELECT a.id AS entity_id,"
        " a.name || ' is out of service but its room has future bookings'"
        " AS detail, a.branch_id AS branch_id FROM equipment_assets a"
        " WHERE a.status = 'out_of_service' AND a.room_id IS NOT NULL"
        " AND EXISTS (SELECT 1 FROM appointments ap"
        "             WHERE ap.room_id = a.room_id"
        "             AND ap.status IN ('booked', 'checked_in')"
        "             AND ap.ends_at > :now)",
        branch_column="a.branch_id",
        order="a.id",
    ),
    branch_check(
        "equipment_record_schedule_mismatch",
        "error",
        "maintenance_record",
        "Maintenance records whose schedule belongs to another asset or task",
        "SELECT r.id AS entity_id,"
        " 'record schedule does not match its asset or task type' AS detail,"
        " a.branch_id AS branch_id FROM maintenance_records r"
        " JOIN equipment_assets a ON a.id = r.asset_id"
        " JOIN maintenance_schedules s ON s.id = r.schedule_id"
        " WHERE s.asset_id != r.asset_id OR s.task_type != r.task_type",
        branch_column="a.branch_id",
        order="r.id",
    ),
)
