"""Equipment assets, maintenance, faults and cold-chain logs."""

from __future__ import annotations

import shlex
import sys
from pathlib import Path
from typing import Any

import pytest

from pawkeeper.branches import create_branch, deactivate_branch
from pawkeeper.equipment import (
    ASSET_CATEGORIES,
    create_equipment_asset,
    get_equipment_asset,
    list_equipment_assets,
    update_equipment_asset,
)
from pawkeeper.equipment_faults import (
    list_fault_reports,
    report_fault,
    resolve_fault,
    start_fault,
)
from pawkeeper.equipment_records import list_maintenance_records, record_maintenance
from pawkeeper.equipment_reporting import (
    calibration_due,
    due_maintenance,
    equipment_detail,
    overdue_maintenance,
    warranty_expiring,
)
from pawkeeper.equipment_schedules import (
    create_maintenance_schedule,
    deactivate_maintenance_schedule,
    list_maintenance_schedules,
)
from pawkeeper.equipment_status import (
    retire_equipment_asset,
    return_to_service,
    take_out_of_service,
)
from pawkeeper.equipment_summaries import (
    asset_branch_summary,
    asset_category_summary,
    fault_branch_summary,
    fault_category_summary,
    maintenance_cost_branch_summary,
    maintenance_cost_category_summary,
)
from pawkeeper.equipment_temperature import (
    list_temperature_logs,
    record_temperature,
    temperature_excursions,
    temperature_summary,
)
from pawkeeper.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from pawkeeper.health import health_report
from pawkeeper.results_equipment import (
    AssetBranchSummary,
    AssetCategorySummary,
    DueSchedule,
    EquipmentAsset,
    EquipmentDetail,
    FaultBranchSummary,
    FaultCategorySummary,
    FaultReport,
    MaintenanceCostBranchSummary,
    MaintenanceCostCategorySummary,
    MaintenanceRecord,
    MaintenanceSchedule,
    OverdueSchedule,
    TemperatureLog,
    TemperatureSummary,
    WarrantyExpiring,
)
from pawkeeper.store import Store
from tests.conftest import (
    ACTOR,
    actor_values,
    assert_export_only,
    book_clinic_appointment,
    database_at_schema,
    err_cli_as,
    merged,
    ok_json_as,
    quality_findings,
    raw_sql,
    seed_legacy_owner,
    seeded_cli_db,
    table_names,
)


def asset(store: Store, **overrides: Any) -> dict[str, Any]:
    values = actor_values(
        name="Anaesthetic machine",
        category="anaesthesia",
        acquired_on="2025-01-15",
        serial_number="SN-001",
        manufacturer="Acme",
        model="A1",
        warranty_until="2027-01-15",
    )
    return dict(create_equipment_asset(store, **merged(values, overrides)))


def fridge(store: Store, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "name": "Vaccine fridge",
        "category": "other",
        "serial_number": "SN-Fridge",
        "storage_min_c": "2.0",
        "storage_max_c": "8.0",
        "warranty_until": None,
    }
    return asset(store, **merged(values, overrides))


def schedule(store: Store, asset_id: int, **overrides: Any) -> dict[str, Any]:
    values = actor_values(
        asset_id=asset_id, task_type="safety_test", interval_days=180, last_done_on="2025-06-01"
    )
    return dict(create_maintenance_schedule(store, **merged(values, overrides)))


def record(store: Store, asset_id: int, **overrides: Any) -> dict[str, Any]:
    values = actor_values(
        asset_id=asset_id,
        result="pass",
        task_type="service",
        external_provider="SafeCo",
        performed_at="2026-01-10T10:00:00Z",
        cost="120.00",
    )
    return dict(record_maintenance(store, **merged(values, overrides)))


def fault(store: Store, clinic: dict[str, int], asset_id: int, **overrides: Any) -> dict[str, Any]:
    values = actor_values(
        asset_id=asset_id,
        reported_by_staff_id=clinic["nurse_id"],
        severity="high",
        description="Alarm sounding",
        reported_at="2026-01-05T09:00:00Z",
    )
    return dict(report_fault(store, **merged(values, overrides)))


def calibration_schedule(store: Store, asset_id: int) -> dict[str, Any]:
    return schedule(
        store, asset_id, task_type="calibration", interval_days=365, last_done_on="2025-02-01"
    )


def north_branch(store: Store) -> None:
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")


def test_asset_register_and_room_branch(store: Store, clinic: dict[str, int]) -> None:
    row = asset(store, room_id=clinic["room_id"], location="Theatre store")
    assert set(row) == set(EquipmentAsset.__annotations__)
    assert row["branch_code"] == "MAIN" and row["room_name"] == "Consult 1"
    assert row["status"] == "in_service" and row["storage_min_c"] is None
    north_branch(store)
    with pytest.raises(ValidationError, match="room .* is at branch MAIN, not NORTH"):
        asset(store, branch="NORTH", room_id=clinic["room_id"], serial_number="SN-002")
    # Serial numbers are network-wide: the same unit cannot register twice.
    with pytest.raises(ConflictError, match="serial number SN-001"):
        asset(store, branch="NORTH", name="Same machine again")
    assert [item["id"] for item in list_equipment_assets(store, search="acme")] == [row["id"]]
    assert list_equipment_assets(store, search="%") == []
    assert len(list_equipment_assets(store, category="anaesthesia", status="in_service")) == 1
    assert list_equipment_assets(store, branch="NORTH") == []
    with pytest.raises(NotFoundError):
        get_equipment_asset(store, 9999)


@pytest.mark.parametrize(
    "overrides",
    [
        {"category": "vehicles"},
        {"acquired_on": "2999-01-01"},
        {"warranty_until": "2024-01-01"},
        {"storage_min_c": "2.0"},
        {"storage_min_c": "8.0", "storage_max_c": "2.0"},
        {"storage_min_c": "2.05", "storage_max_c": "8.0"},
        {"name": "  "},
    ],
)
def test_asset_validation(store: Store, overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        asset(store, **overrides)


def test_asset_update_and_clears(store: Store, clinic: dict[str, int]) -> None:
    row = fridge(store)
    updated = update_equipment_asset(
        store,
        actor=ACTOR,
        asset_id=row["id"],
        location="Dispensary",
        room_id=clinic["room_id"],
        storage_min_c="1.0",
        storage_max_c="6.0",
        warranty_until="2028-01-15",
    )
    assert updated["storage_min_c"] == "1.0" and updated["room_name"] == "Consult 1"
    cleared = update_equipment_asset(
        store,
        actor=ACTOR,
        asset_id=row["id"],
        clear_warranty=True,
        clear_room=True,
        clear_storage_range=True,
        manufacturer="",
    )
    assert cleared["warranty_until"] is None and cleared["room_id"] is None
    assert cleared["storage_max_tenths"] is None and cleared["manufacturer"] is None
    with pytest.raises(ValidationError, match="nothing to update"):
        update_equipment_asset(store, actor=ACTOR, asset_id=row["id"])
    for conflict in (
        {"warranty_until": "2028-01-01", "clear_warranty": True},
        {"room_id": clinic["room_id"], "clear_room": True},
        {"storage_min_c": "1.0", "storage_max_c": "6.0", "clear_storage_range": True},
    ):
        with pytest.raises(ValidationError, match="or clear it, not both"):
            update_equipment_asset(store, actor=ACTOR, asset_id=row["id"], **conflict)
    other = asset(store)
    with pytest.raises(ConflictError, match="serial number SN-001"):
        update_equipment_asset(store, actor=ACTOR, asset_id=row["id"], serial_number="SN-001")
    assert other["id"] != row["id"]


def test_schedule_derivation_and_duplicate_guard(store: Store) -> None:
    row = asset(store)
    first = schedule(store, row["id"])
    assert set(first) == set(MaintenanceSchedule.__annotations__)
    assert first["first_due_on"] == "2025-11-28" and first["next_due_on"] == "2025-11-28"
    with pytest.raises(ConflictError, match="already has an active safety_test"):
        schedule(store, row["id"])
    cleaning = schedule(store, row["id"], task_type="cleaning", interval_days=30, last_done_on=None)
    assert cleaning["next_due_on"] == "2025-02-14"  # acquired + interval
    explicit = schedule(
        store,
        row["id"],
        task_type="service",
        interval_days=365,
        last_done_on=None,
        first_due_on="2026-03-01",
    )
    assert explicit["next_due_on"] == "2026-03-01"
    with pytest.raises(ValidationError, match="not both"):
        schedule(store, row["id"], task_type="calibration", first_due_on="2026-01-01")
    with pytest.raises(ValidationError, match="before the asset was acquired"):
        schedule(store, row["id"], task_type="calibration", last_done_on="2024-01-01")
    off = deactivate_maintenance_schedule(store, actor=ACTOR, schedule_id=first["id"])
    assert off["active"] is False
    with pytest.raises(InvalidStateError, match="already inactive"):
        deactivate_maintenance_schedule(store, actor=ACTOR, schedule_id=first["id"])
    again = schedule(store, row["id"], last_done_on="2026-01-01")
    assert again["id"] != first["id"]
    assert len(list_maintenance_schedules(store, asset_id=row["id"], active_only=True)) == 3
    assert len(list_maintenance_schedules(store, task_type="cleaning")) == 1


def test_record_fail_conditional_pass_cycle(store: Store, clinic: dict[str, int]) -> None:
    row = asset(store)
    plan = schedule(store, row["id"])
    failed = record(
        store,
        row["id"],
        schedule_id=plan["id"],
        task_type=None,
        result="fail",
        performed_at="2025-12-20T10:00:00Z",
        cost="150.00",
    )
    assert set(failed) == set(MaintenanceRecord.__annotations__)
    assert failed["task_type"] == "safety_test" and failed["cost"] == "150.00"
    assert get_equipment_asset(store, row["id"])["status"] == "out_of_service"
    with pytest.raises(InvalidStateError, match="last failed maintenance"):
        return_to_service(store, actor=ACTOR, asset_id=row["id"])
    conditional = record(
        store,
        row["id"],
        schedule_id=plan["id"],
        task_type=None,
        result="conditional",
        certificate_reference="CERT-C",
        performed_at="2025-12-21T10:00:00Z",
    )
    assert conditional["result"] == "conditional"
    # Conditional advances the schedule but does not return the asset.
    assert get_equipment_asset(store, row["id"])["status"] == "out_of_service"
    assert list_maintenance_schedules(store, asset_id=row["id"])[0]["last_done_on"] == "2025-12-21"
    passed = record(
        store,
        row["id"],
        schedule_id=plan["id"],
        task_type=None,
        result="pass",
        certificate_reference="CERT-1",
        performed_at="2025-12-22T10:00:00Z",
        next_due_override="2026-06-30",
        performed_by_staff_id=clinic["veterinarian_id"],
        external_provider=None,
    )
    assert passed["performed_by_name"] == "Grace Hopper"
    assert get_equipment_asset(store, row["id"])["status"] == "in_service"
    current = list_maintenance_schedules(store, asset_id=row["id"])[0]
    assert current["next_due_on"] == "2026-06-30"  # override wins
    # A backdated pass cannot move last_done backwards.
    record(
        store,
        row["id"],
        schedule_id=plan["id"],
        task_type=None,
        result="pass",
        certificate_reference="CERT-0",
        performed_at="2025-12-01T10:00:00Z",
    )
    current = list_maintenance_schedules(store, asset_id=row["id"])[0]
    assert current["last_done_on"] == "2025-12-22"
    assert len(list_maintenance_records(store, asset_id=row["id"], result="pass")) == 2
    assert len(list_maintenance_records(store, from_date="2025-12-20", to_date="2025-12-21")) == 2


def test_record_validation(store: Store, clinic: dict[str, int]) -> None:
    row = asset(store)
    other = fridge(store)
    plan = schedule(store, row["id"])
    cases: list[dict[str, Any]] = [
        {"external_provider": None},  # no performer
        {"performed_by_staff_id": clinic["veterinarian_id"]},  # both performers
        {"task_type": None},  # ad-hoc without a task
        {"schedule_id": plan["id"], "task_type": "cleaning"},  # task mismatch
        {"result": "fail", "next_due_override": "2026-06-01", "schedule_id": plan["id"]},
        {"next_due_override": "2026-06-01"},  # override without schedule
        {"cost": "-1.00"},
        {"cost": "1.234"},
        {"performed_at": "2024-01-01T10:00:00Z"},  # before acquisition
        {"task_type": "calibration"},  # pass without certificate
        {"cost": "1000000.01"},
        {"schedule_id": plan["id"], "next_due_override": "2026-01-01"},
    ]
    for overrides in cases:
        with pytest.raises(ValidationError):
            record(store, row["id"], **overrides)
    with pytest.raises(ValidationError, match="different asset"):
        record(store, other["id"], schedule_id=plan["id"], task_type=None)
    deactivate_maintenance_schedule(store, actor=ACTOR, schedule_id=plan["id"])
    with pytest.raises(ValidationError, match="inactive"):
        record(store, row["id"], schedule_id=plan["id"], task_type=None)


def test_fault_lifecycle_and_critical_guard(store: Store, clinic: dict[str, int]) -> None:
    row = asset(store)
    minor = fault(store, clinic, row["id"])
    assert set(minor) == set(FaultReport.__annotations__)
    assert minor["downtime_minutes"] is None
    assert get_equipment_asset(store, row["id"])["status"] == "in_service"
    started = start_fault(store, actor=ACTOR, fault_id=minor["id"])
    assert started["status"] == "in_progress"
    with pytest.raises(InvalidStateError, match="not open"):
        start_fault(store, actor=ACTOR, fault_id=minor["id"])
    resolved = resolve_fault(
        store,
        actor=ACTOR,
        fault_id=minor["id"],
        resolved_by_staff_id=clinic["veterinarian_id"],
        resolution="Reset and tested",
        resolved_at="2026-01-05T15:30:00Z",
    )
    assert resolved["downtime_minutes"] == 390
    with pytest.raises(InvalidStateError, match="already resolved"):
        resolve_fault(
            store,
            actor=ACTOR,
            fault_id=minor["id"],
            resolved_by_staff_id=clinic["veterinarian_id"],
            resolution="again",
        )
    critical = fault(
        store,
        clinic,
        row["id"],
        severity="critical",
        description="Gas leak",
        reported_at="2026-01-06T09:00:00Z",
    )
    assert get_equipment_asset(store, row["id"])["status"] == "out_of_service"
    with pytest.raises(InvalidStateError, match="open critical fault"):
        return_to_service(store, actor=ACTOR, asset_id=row["id"])
    resolve_fault(
        store,
        actor=ACTOR,
        fault_id=critical["id"],
        resolved_by_staff_id=clinic["veterinarian_id"],
        resolution="Seal replaced",
        resolved_at="2026-01-06T12:00:00Z",
    )
    # Resolving alone does not return kit after a critical fault...
    assert get_equipment_asset(store, row["id"])["status"] == "out_of_service"
    # ...a passing maintenance act does.
    record(store, row["id"], performed_at="2026-01-06T13:00:00Z")
    assert get_equipment_asset(store, row["id"])["status"] == "in_service"
    assert len(list_fault_reports(store, status="resolved", severity="critical")) == 1
    with pytest.raises(ValidationError, match="before the fault was reported"):
        resolve_fault(
            store,
            actor=ACTOR,
            fault_id=fault(store, clinic, row["id"])["id"],
            resolved_by_staff_id=clinic["veterinarian_id"],
            resolution="time travel",
            resolved_at="2026-01-01T09:00:00Z",
        )


def test_status_moves_and_retirement(store: Store, clinic: dict[str, int]) -> None:
    row = asset(store)
    plan = schedule(store, row["id"])
    out = take_out_of_service(store, actor=ACTOR, asset_id=row["id"], reason="Noisy bearing")
    assert out["status_reason"] == "Noisy bearing"
    with pytest.raises(InvalidStateError, match="not in_service"):
        take_out_of_service(store, actor=ACTOR, asset_id=row["id"], reason="again")
    back = return_to_service(store, actor=ACTOR, asset_id=row["id"])
    assert back["status"] == "in_service" and back["status_reason"] is None
    open_fault = fault(store, clinic, row["id"])
    with pytest.raises(InvalidStateError, match="open fault"):
        retire_equipment_asset(store, actor=ACTOR, asset_id=row["id"], reason="End of life")
    resolve_fault(
        store,
        actor=ACTOR,
        fault_id=open_fault["id"],
        resolved_by_staff_id=clinic["veterinarian_id"],
        resolution="Fixed",
        resolved_at="2026-01-05T12:00:00Z",
    )
    retired = retire_equipment_asset(
        store,
        actor=ACTOR,
        asset_id=row["id"],
        reason="End of life",
        retired_at="2026-02-01T09:00:00Z",
    )
    assert retired["status"] == "retired" and retired["retired_at"] == "2026-02-01T09:00:00Z"
    assert list_maintenance_schedules(store, asset_id=row["id"])[0]["active"] is False
    assert plan["active"] is True  # the pre-retirement snapshot
    for call in (
        lambda: schedule(store, row["id"], task_type="cleaning"),
        lambda: record(store, row["id"]),
        lambda: fault(store, clinic, row["id"]),
        lambda: update_equipment_asset(store, actor=ACTOR, asset_id=row["id"], location="Skip"),
        lambda: retire_equipment_asset(store, actor=ACTOR, asset_id=row["id"], reason="again"),
    ):
        with pytest.raises(InvalidStateError):
            call()


def test_temperature_logs_excursions_and_snapshot(store: Store, clinic: dict[str, int]) -> None:
    row = fridge(store)
    freezer = asset(
        store,
        name="Freezer",
        category="other",
        serial_number="SN-Freezer",
        storage_min_c="-25.0",
        storage_max_c="-15.0",
        warranty_until=None,
    )
    warm = record_temperature(
        store,
        actor=ACTOR,
        asset_id=row["id"],
        recorded_by_staff_id=clinic["nurse_id"],
        temperature_c="9.5",
        recorded_at="2026-01-03T08:00:00Z",
    )
    assert set(warm) == set(TemperatureLog.__annotations__)
    assert warm["excursion"] is True and warm["in_range"] is False
    assert warm["temperature_c"] == "9.5" and warm["storage_max_c"] == "8.0"
    cold = record_temperature(
        store,
        actor=ACTOR,
        asset_id=freezer["id"],
        recorded_by_staff_id=clinic["nurse_id"],
        temperature_c="-18.0",
        recorded_at="2026-01-03T08:00:00Z",
    )
    assert cold["in_range"] is True and cold["temperature_tenths"] == -180
    # Tightening the range does not rewrite past excursions.
    update_equipment_asset(
        store, actor=ACTOR, asset_id=row["id"], storage_min_c="2.0", storage_max_c="6.0"
    )
    record_temperature(
        store,
        actor=ACTOR,
        asset_id=row["id"],
        recorded_by_staff_id=clinic["nurse_id"],
        temperature_c="7.0",
        recorded_at="2026-01-04T08:00:00Z",
    )
    excursions = temperature_excursions(store, asset_id=row["id"])
    assert [item["temperature_c"] for item in excursions] == ["7.0", "9.5"]
    assert len(list_temperature_logs(store, excursions_only=True)) == 2
    summary = {item["asset_id"]: item for item in temperature_summary(store)}
    assert set(summary[row["id"]]) == set(TemperatureSummary.__annotations__)
    assert summary[row["id"]]["logs"] == 2 and summary[row["id"]]["excursions"] == 2
    assert summary[row["id"]]["excursion_percent"] == 100.0
    assert summary[freezer["id"]]["latest_temperature_c"] == "-18.0"
    plain = asset(store)
    with pytest.raises(ValidationError, match="no storage range"):
        record_temperature(
            store,
            actor=ACTOR,
            asset_id=plain["id"],
            recorded_by_staff_id=clinic["nurse_id"],
            temperature_c="4.0",
        )
    with pytest.raises(ValidationError, match="one place"):
        record_temperature(
            store,
            actor=ACTOR,
            asset_id=row["id"],
            recorded_by_staff_id=clinic["nurse_id"],
            temperature_c="4.55",
        )


def test_due_overdue_calibration_and_warranty(store: Store) -> None:
    machine = asset(store)
    schedule(store, machine["id"])  # safety test due 2025-11-28
    xray = asset(
        store,
        name="X-ray",
        category="imaging",
        serial_number="SN-Xray",
        warranty_until="2026-03-01",
    )
    calibration_schedule(store, xray["id"])
    analyser = asset(
        store,
        name="Analyser",
        category="lab",
        serial_number="SN-Lab",
        warranty_until=None,
    )
    schedule(
        store,
        analyser["id"],
        task_type="calibration",
        interval_days=90,
        last_done_on="2025-12-01",
    )
    overdue = overdue_maintenance(store, as_of="2026-01-01")
    assert set(overdue[0]) == set(OverdueSchedule.__annotations__)
    assert [(item["asset_name"], item["days_overdue"]) for item in overdue] == [
        ("Anaesthetic machine", 34)
    ]
    assert overdue_maintenance(store, as_of="2025-11-28") == []  # due today
    due = due_maintenance(store, as_of="2026-01-15", within_days=30)
    assert set(due[0]) == set(DueSchedule.__annotations__)
    assert [item["asset_name"] for item in due] == ["Anaesthetic machine", "X-ray"]
    assert due[0]["days_until_due"] < 0 < due[1]["days_until_due"]
    calibration = calibration_due(store, as_of="2026-01-15", within_days=60)
    assert [item["asset_name"] for item in calibration] == ["X-ray", "Analyser"]
    expiring = warranty_expiring(store, as_of="2026-01-15", within_days=90)
    assert set(expiring[0]) == set(WarrantyExpiring.__annotations__)
    assert [(item["name"], item["days_remaining"]) for item in expiring] == [("X-ray", 45)]
    detail = equipment_detail(store, machine["id"])
    assert set(detail) == set(EquipmentDetail.__annotations__)
    assert detail["asset"]["id"] == machine["id"] and len(detail["schedules"]) == 1


def test_summaries_zero_rows_ageing_and_cost(store: Store, clinic: dict[str, int]) -> None:
    machine = asset(store)
    schedule(store, machine["id"])
    record(store, machine["id"], cost="100.00", performed_at="2026-01-10T10:00:00Z")
    record(
        store,
        machine["id"],
        result="fail",
        cost="50.00",
        performed_at="2026-01-11T10:00:00Z",
    )
    fault(store, clinic, machine["id"], severity="critical", reported_at="2025-12-01T09:00:00Z")
    fault(store, clinic, machine["id"], severity="low", reported_at="2026-01-30T09:00:00Z")
    branches = asset_branch_summary(store, as_of="2026-02-01")
    assert set(branches[0]) == set(AssetBranchSummary.__annotations__)
    assert branches[0]["assets"] == 1 and branches[0]["out_of_service"] == 1
    assert branches[0]["open_faults"] == 2 and branches[0]["critical_open_faults"] == 1
    assert branches[0]["overdue_schedules"] == 1
    categories = asset_category_summary(store, as_of="2026-02-01")
    assert set(categories[0]) == set(AssetCategorySummary.__annotations__)
    assert [item["category"] for item in categories] == list(ASSET_CATEGORIES)
    assert categories[1]["assets"] == 0
    fault_branches = fault_branch_summary(store, as_of="2026-02-01")
    assert set(fault_branches[0]) == set(FaultBranchSummary.__annotations__)
    assert fault_branches[0]["aged_over_30_days"] == 1
    assert fault_branches[0]["aged_2_7_days"] == 1
    assert fault_branches[0]["open_critical"] == 1
    assert fault_branches[0]["oldest_open_reported_at"] == "2025-12-01T09:00:00Z"
    fault_categories = fault_category_summary(store, as_of="2026-02-01")
    assert set(fault_categories[0]) == set(FaultCategorySummary.__annotations__)
    assert fault_categories[0]["faults"] == 2 and fault_categories[1]["faults"] == 0
    costs = maintenance_cost_branch_summary(store)
    assert set(costs[0]) == set(MaintenanceCostBranchSummary.__annotations__)
    assert costs[0]["total_cost"] == "150.00" and costs[0]["average_cost"] == "75.00"
    assert costs[0]["pass_count"] == 1 and costs[0]["fail_count"] == 1
    january = maintenance_cost_branch_summary(store, from_date="2026-01-01", to_date="2026-01-10")
    assert january[0]["records"] == 1
    cost_categories = maintenance_cost_category_summary(store)
    assert set(cost_categories[0]) == set(MaintenanceCostCategorySummary.__annotations__)
    assert cost_categories[0]["external_records"] == 2
    assert cost_categories[1]["total_cost"] == "0.00"
    assert cost_categories[1]["average_cost"] is None


def test_quality_checks(store: Store, clinic: dict[str, int]) -> None:
    machine = asset(store, room_id=clinic["room_id"], warranty_until="2025-06-01")
    schedule(store, machine["id"])  # safety test overdue by 2026-06-01
    xray = asset(store, name="X-ray", category="imaging", serial_number="SN-Xray")
    calibration_schedule(store, xray["id"])
    assert len(quality_findings(store, "equipment_warranty_expired_in_service")) == 1
    critical = fault(
        store,
        clinic,
        machine["id"],
        severity="critical",
        reported_at="2026-05-20T09:00:00Z",
    )
    cold = fridge(store)
    record_temperature(
        store,
        actor=ACTOR,
        asset_id=cold["id"],
        recorded_by_staff_id=clinic["nurse_id"],
        temperature_c="12.0",
        recorded_at="2026-05-30T08:00:00Z",
    )
    book_clinic_appointment(store, clinic, starts_at="2026-06-02T10:00:00Z", reason="check")
    for code in (
        "equipment_safety_test_overdue",
        "equipment_calibration_overdue",
        "equipment_open_critical_fault",
        "equipment_temperature_excursion_recent",
        "equipment_out_of_service_room_booked",
    ):
        findings = quality_findings(store, code)
        assert len(findings) == 1, code
        assert findings[0]["branch_code"] == "MAIN", code
    assert (
        quality_findings(store, "equipment_open_critical_fault")[0]["entity_id"] == critical["id"]
    )
    # Corruption the domain refuses, written raw for the checks to find.
    record(store, xray["id"], result="fail", performed_at="2026-05-01T10:00:00Z")
    raw_sql(store, "UPDATE equipment_assets SET status = 'in_service' WHERE id = ?", (xray["id"],))
    assert len(quality_findings(store, "equipment_failed_but_in_service")) == 1
    retired = asset(store, name="Old pump", category="surgical", serial_number="SN-Old")
    plan = schedule(store, retired["id"], task_type="cleaning", last_done_on="2026-01-01")
    retire_equipment_asset(store, actor=ACTOR, asset_id=retired["id"], reason="worn out")
    raw_sql(
        store,
        "UPDATE maintenance_schedules SET active = 1 WHERE id = ?",
        (plan["id"],),
    )
    raw_sql(
        store,
        "INSERT INTO fault_reports (asset_id, reported_by_staff_id, reported_at,"
        " severity, description, created_by, created_at)"
        " VALUES (?, ?, '2026-05-01T09:00:00Z', 'low', 'rattle', 'raw',"
        " '2026-05-01T09:00:00Z')",
        (retired["id"], clinic["nurse_id"]),
    )
    raw_sql(
        store,
        "INSERT INTO maintenance_records (asset_id, schedule_id, task_type,"
        " external_provider, performed_at, result, created_by, created_at)"
        " VALUES (?, ?, 'service', 'SafeCo', '2026-05-02T10:00:00Z', 'pass',"
        " 'raw', '2026-05-02T10:00:00Z')",
        (machine["id"], plan["id"]),
    )
    for code in (
        "equipment_active_schedule_on_retired",
        "equipment_retired_open_fault",
        "equipment_record_schedule_mismatch",
    ):
        assert len(quality_findings(store, code)) == 1, code


def test_branch_deactivation_blocked_by_in_service_asset(store: Store) -> None:
    north_branch(store)
    row = asset(store, branch="NORTH")
    with pytest.raises(InvalidStateError, match="in-service equipment"):
        deactivate_branch(store, actor=ACTOR, ref="NORTH")
    take_out_of_service(store, actor=ACTOR, asset_id=row["id"], reason="awaiting parts")
    assert deactivate_branch(store, actor=ACTOR, ref="NORTH")["status"] == "inactive"


def test_export_health_and_migration_40(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    row = fridge(store)
    plan = schedule(store, row["id"], task_type="cleaning", interval_days=30)
    record(store, row["id"], schedule_id=plan["id"], task_type=None)
    fault(store, clinic, row["id"])
    record_temperature(
        store,
        actor=ACTOR,
        asset_id=row["id"],
        recorded_by_staff_id=clinic["nurse_id"],
        temperature_c="4.0",
        recorded_at="2026-01-03T08:00:00Z",
    )
    assert store.schema_version == 46
    health = health_report(store)
    assert health["status"] == "ok"
    for table in (
        "equipment_assets",
        "maintenance_schedules",
        "maintenance_records",
        "fault_reports",
        "temperature_logs",
    ):
        assert health["counts"][table] == 1, table
    assert_export_only(
        store,
        tmp_path,
        (
            "equipment_assets",
            "maintenance_schedules",
            "maintenance_records",
            "fault_reports",
            "temperature_logs",
        ),
    )
    path = tmp_path / "old.db"
    seed_legacy_owner(database_at_schema(path, 39))
    with Store(path) as upgraded:
        assert upgraded.schema_version == 46
        assert {
            "equipment_assets",
            "maintenance_schedules",
            "maintenance_records",
            "fault_reports",
            "temperature_logs",
        } <= table_names(upgraded)


@pytest.mark.skipif(sys.platform == "win32", reason="shlex.split corrupts Windows paths")
def test_equipment_flow_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = seeded_cli_db(tmp_path)

    def run(command: str) -> Any:
        return ok_json_as(db, ACTOR, capsys, *shlex.split(command))

    row = run(
        "equipment add --name 'Anaesthetic machine' --category anaesthesia"
        " --acquired-on 2025-01-15 --serial-number SN-001 --warranty-until 2027-01-15"
    )
    assert row["id"] == 1 and row["status"] == "in_service"
    plan = run(
        "equipment schedule-add --asset-id 1 --task-type safety_test"
        " --interval-days 180 --last-done-on 2025-06-01"
    )
    assert plan["next_due_on"] == "2025-11-28"
    assert run("equipment overdue --as-of 2026-01-01")[0]["days_overdue"] == 34
    failed = run(
        "equipment record-add --asset-id 1 --schedule-id 1 --result fail"
        " --external-provider SafeCo --performed-at 2025-12-20T10:00:00Z --cost 150.00"
    )
    assert failed["result"] == "fail"
    assert run("equipment show 1")["asset"]["status"] == "out_of_service"
    run(
        "equipment record-add --asset-id 1 --schedule-id 1 --result pass"
        " --external-provider SafeCo --performed-at 2025-12-22T10:00:00Z"
        " --certificate-reference CERT-1 --next-due-override 2026-06-30"
    )
    assert run("equipment show 1")["asset"]["status"] == "in_service"
    reported = run(
        "equipment fault-report --asset-id 1 --reported-by-staff-id 1"
        " --severity critical --description 'Gas leak'"
        " --reported-at 2026-01-06T09:00:00Z"
    )
    assert run("equipment show 1")["asset"]["status"] == "out_of_service"
    resolved = run(
        f"equipment fault-resolve {reported['id']} --resolved-by-staff-id 1"
        " --resolution 'Seal replaced' --resolved-at 2026-01-06T12:00:00Z"
    )
    assert resolved["downtime_minutes"] == 180
    run(
        "equipment record-add --asset-id 1 --task-type service --result pass"
        " --performed-by-staff-id 1 --performed-at 2026-01-06T13:00:00Z"
    )
    fridge_row = run(
        "equipment add --name 'Vaccine fridge' --category other"
        " --acquired-on 2025-02-01 --serial-number SN-Fridge"
        " --storage-min-c 2.0 --storage-max-c 8.0"
    )
    run(
        f"equipment temp-log --asset-id {fridge_row['id']}"
        " --recorded-by-staff-id 1 --temperature-c 9.5"
        " --recorded-at 2026-01-07T08:00:00Z"
    )
    assert run("equipment excursions")[0]["temperature_c"] == "9.5"
    assert run("equipment temp-summary")[0]["excursions"] == 1
    assert run("equipment asset-summary --as-of 2026-01-08")[0]["assets"] == 2
    assert run("equipment category-summary --as-of 2026-01-08")[0]["category"] == "anaesthesia"
    assert run("equipment fault-summary --as-of 2026-01-08")[0]["critical"] == 1
    assert run("equipment cost-summary")[0]["total_cost"] == "150.00"
    assert len(run("equipment list --search anaesthetic")) == 1
    code, err = err_cli_as(db, ACTOR, capsys, "equipment", "show", "9999")
    assert code == 1 and "does not exist" in err
    code, err = err_cli_as(
        db,
        ACTOR,
        capsys,
        "equipment",
        "add",
        "--name",
        "Future kit",
        "--category",
        "lab",
        "--acquired-on",
        "2999-01-01",
    )
    assert code == 2 and "future" in err


def test_before_acquisition_boundaries(store: Store, clinic: dict[str, int]) -> None:
    row = fridge(store)
    with pytest.raises(ValidationError, match="first due on"):
        schedule(
            store, row["id"], task_type="cleaning", first_due_on="2024-12-31", last_done_on=None
        )
    with pytest.raises(ValidationError, match="reported at"):
        fault(store, clinic, row["id"], reported_at="2024-12-31T09:00:00Z")
    with pytest.raises(ValidationError, match="recorded at"):
        record_temperature(
            store,
            actor=ACTOR,
            asset_id=row["id"],
            recorded_by_staff_id=clinic["nurse_id"],
            recorded_at="2024-12-31T09:00:00Z",
            temperature_c="4.0",
        )
    with pytest.raises(InvalidStateError, match="not out_of_service"):
        return_to_service(store, actor=ACTOR, asset_id=row["id"])
    assert [item["id"] for item in list_equipment_assets(store, room_id=clinic["room_id"])] == []
