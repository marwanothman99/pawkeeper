"""Fluid-therapy plans, administrations and treatment sheets."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from conftest import (
    ACTOR,
    actor_values,
    assert_export_only,
    create_inactive_veterinarian,
    create_second_animal,
    database_at_schema,
    err_cli_as,
    ok_cli_as,
    ok_json_as,
    quality_findings,
    raw_sql,
    seed_legacy_owner,
    seeded_cli_db,
    table_names,
)
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.fluid_therapy import (
    close_fluid_plan,
    fluid_balance,
    get_fluid_administration,
    get_fluid_plan,
    list_fluid_administrations,
    list_fluid_plans,
    prescribe_fluid_plan,
    record_fluid_administration,
)
from vetora.health import health_report
from vetora.hospital import admit_animal, create_ward_cage
from vetora.hospital_lifecycle import discharge_admission, end_admission
from vetora.registry import create_staff
from vetora.results_fluid import (
    FluidAdministration,
    FluidBalance,
    FluidPlan,
    TreatmentTask,
    WardWorkload,
)
from vetora.store import Store
from vetora.treatment_tasks import (
    get_treatment_task,
    list_treatment_tasks,
    overdue_treatment_tasks,
    resolve_treatment_task,
    schedule_treatment_tasks,
    ward_workload,
)

ADMITTED = "2026-02-27T09:00:00Z"
STARTED = "2026-02-27T09:30:00Z"


def admission(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    cage = create_ward_cage(store, actor=ACTOR, name="Ward 1", kind="standard", capacity=2)
    values = actor_values(
        overrides,
        animal_id=clinic["animal_id"],
        cage_id=cage["id"],
        attending_vet_id=clinic["veterinarian_id"],
        reason="vomiting",
        admitted_at=ADMITTED,
    )
    return dict(admit_animal(store, **values))


def plan(store: Store, clinic: dict[str, int], admission_id: int, **kw: Any) -> dict[str, Any]:
    values = actor_values(
        kw,
        admission_id=admission_id,
        prescribed_by=clinic["veterinarian_id"],
        fluid_type="lactated_ringers",
        rate_ml_per_kg_hr_tenths=50,
        weight_kg_tenths=82,
        dehydration_percent=5,
        maintenance_ml_per_day=410,
        ongoing_losses_ml_per_day=100,
        started_at=STARTED,
    )
    return dict(prescribe_fluid_plan(store, **values))


def administer(store: Store, clinic: dict[str, int], plan_id: int, **kw: Any) -> dict[str, Any]:
    values = actor_values(
        kw,
        plan_id=plan_id,
        recorded_by=clinic["nurse_id"],
        volume_ml=82,
        losses_ml=10,
        recorded_at="2026-02-27T11:30:00Z",
    )
    return dict(record_fluid_administration(store, **values))


def tasks(store: Store, admission_id: int, **kw: Any) -> list[dict[str, Any]]:
    values = actor_values(
        kw,
        admission_id=admission_id,
        task_type="medication",
        description="maropitant 8 mg IV",
        scheduled_at="2026-02-27T10:00:00Z",
    )
    return [dict(row) for row in schedule_treatment_tasks(store, **values)]


def receptionist(store: Store) -> dict[str, Any]:
    return dict(
        create_staff(
            store,
            actor=ACTOR,
            full_name="Rita Desk",
            role="receptionist",
            email="rita@example.com",
        )
    )


def test_prescribe_derives_animal_deficit_and_variance(
    store: Store, clinic: dict[str, int]
) -> None:
    stay = admission(store, clinic)
    prescribed = plan(store, clinic, stay["id"])
    assert set(prescribed) == set(FluidPlan.__annotations__)
    assert prescribed["animal_id"] == clinic["animal_id"]
    assert prescribed["animal_name"] == "Biscuit"
    assert prescribed["rate_ml_per_kg_hr"] == 5.0
    assert prescribed["weight_kg"] == 8.2
    assert prescribed["deficit_ml"] == 410  # 8.2 kg x 5% x 10
    assert prescribed["status"] == "active"
    assert prescribed["administered_ml"] == 0
    charted = administer(store, clinic, prescribed["id"])
    assert set(charted) == set(FluidAdministration.__annotations__)
    assert charted["route"] == "iv" and charted["admission_id"] == stay["id"]
    closed = dict(
        close_fluid_plan(
            store,
            actor=ACTOR,
            plan_id=prescribed["id"],
            stopped_by=clinic["nurse_id"],
            new_status="completed",
            at="2026-02-27T13:30:00Z",
        )
    )
    # 5 ml/kg/hr x 8.2 kg x 4 h = 164 ml expected, 82 given.
    assert closed["expected_ml"] == 164.0
    assert closed["variance_ml"] == -82.0
    assert closed["variance_percent"] == -50.0
    assert closed["losses_ml"] == 10
    assert list_fluid_plans(store, admission_id=stay["id"], status="completed")
    assert list_fluid_plans(store, admission_id=stay["id"], status="active") == []
    assert [row["id"] for row in list_fluid_administrations(store, plan_id=prescribed["id"])] == [
        charted["id"]
    ]
    assert get_fluid_administration(store, charted["id"])["volume_ml"] == 82
    with pytest.raises(NotFoundError, match="fluid plan 99"):
        get_fluid_plan(store, 99)


def test_prescribe_rules(store: Store, clinic: dict[str, int]) -> None:
    stay = admission(store, clinic)
    bad: list[dict[str, Any]] = [
        {"fluid_type": "tap_water"},
        {"rate_ml_per_kg_hr_tenths": 0},
        {"rate_ml_per_kg_hr_tenths": 1001},
        {"weight_kg_tenths": 0},
        {"dehydration_percent": 16},
        {"maintenance_ml_per_day": -1},
        {"ongoing_losses_ml_per_day": 20001},
        # 100 ml/kg/hr at 30 kg implies 3000 ml/hr, over the ceiling.
        {"rate_ml_per_kg_hr_tenths": 1000, "weight_kg_tenths": 300},
        {"prescribed_by": clinic["nurse_id"]},
        {"started_at": "2026-02-27T08:00:00Z"},
        {"started_at": "2999-01-01T00:00:00Z"},
    ]
    for overrides in bad:
        with pytest.raises(ValidationError):
            plan(store, clinic, stay["id"], **overrides)
    inactive = create_inactive_veterinarian(store)
    with pytest.raises(InvalidStateError, match="inactive"):
        plan(store, clinic, stay["id"], prescribed_by=inactive["id"])
    with pytest.raises(NotFoundError, match="admission 99"):
        plan(store, clinic, 99)
    end_admission(
        store,
        actor=ACTOR,
        admission_id=stay["id"],
        new_status="transferred",
        reason="specialist",
        at="2026-02-28T09:00:00Z",
    )
    with pytest.raises(InvalidStateError, match="no longer in the ward"):
        plan(store, clinic, stay["id"], started_at="2026-02-28T10:00:00Z")


def test_administer_and_close_rules(store: Store, clinic: dict[str, int]) -> None:
    stay = admission(store, clinic)
    prescribed = plan(store, clinic, stay["id"])
    desk = receptionist(store)
    for overrides in (
        {"volume_ml": 0},
        {"volume_ml": 10001},
        {"losses_ml": -1},
        {"route": "oral"},
        {"recorded_by": desk["id"]},
        {"recorded_at": "2026-02-27T09:00:00Z"},
    ):
        with pytest.raises(ValidationError):
            administer(store, clinic, prescribed["id"], **overrides)
    with pytest.raises(ValidationError, match="stop reason"):
        close_fluid_plan(
            store,
            actor=ACTOR,
            plan_id=prescribed["id"],
            stopped_by=clinic["nurse_id"],
            new_status="stopped",
        )
    with pytest.raises(ValidationError, match="no stop reason"):
        close_fluid_plan(
            store,
            actor=ACTOR,
            plan_id=prescribed["id"],
            stopped_by=clinic["nurse_id"],
            new_status="completed",
            reason="done",
        )
    with pytest.raises(ValidationError, match="before the plan starts"):
        close_fluid_plan(
            store,
            actor=ACTOR,
            plan_id=prescribed["id"],
            stopped_by=clinic["nurse_id"],
            new_status="completed",
            at="2026-02-27T09:00:00Z",
        )
    # Discharge waits for the active plan, like an active order.
    with pytest.raises(InvalidStateError, match="active fluid"):
        discharge_admission(
            store,
            actor=ACTOR,
            admission_id=stay["id"],
            summary="well",
            discharged_by=clinic["veterinarian_id"],
            at="2026-02-28T09:00:00Z",
        )
    stopped = dict(
        close_fluid_plan(
            store,
            actor=ACTOR,
            plan_id=prescribed["id"],
            stopped_by=clinic["veterinarian_id"],
            new_status="stopped",
            reason="eating and drinking",
            at="2026-02-27T13:30:00Z",
        )
    )
    assert stopped["stop_reason"] == "eating and drinking"
    with pytest.raises(InvalidStateError, match="already stopped"):
        close_fluid_plan(
            store,
            actor=ACTOR,
            plan_id=prescribed["id"],
            stopped_by=clinic["nurse_id"],
            new_status="completed",
        )
    with pytest.raises(InvalidStateError, match="is stopped"):
        administer(store, clinic, prescribed["id"])
    discharged = discharge_admission(
        store,
        actor=ACTOR,
        admission_id=stay["id"],
        summary="well",
        discharged_by=clinic["veterinarian_id"],
        at="2026-02-28T09:00:00Z",
    )
    assert discharged["status"] == "discharged"


def test_fluid_balance_zeroes_and_totals(store: Store, clinic: dict[str, int]) -> None:
    stay = admission(store, clinic)
    empty = fluid_balance(store, admission_id=stay["id"])
    assert set(empty) == set(FluidBalance.__annotations__)
    assert empty["plans"] == 0 and empty["net_ml"] == 0
    first = plan(store, clinic, stay["id"])
    administer(store, clinic, first["id"], volume_ml=200, losses_ml=30)
    second = plan(
        store,
        clinic,
        stay["id"],
        fluid_type="normal_saline",
        dehydration_percent=0,
        maintenance_ml_per_day=0,
        ongoing_losses_ml_per_day=0,
    )
    administer(store, clinic, second["id"], volume_ml=50, losses_ml=5, route="sc")
    balance = fluid_balance(store, admission_id=stay["id"])
    assert balance["plans"] == 2 and balance["active_plans"] == 2
    assert balance["administrations"] == 2
    assert balance["administered_ml"] == 250 and balance["losses_ml"] == 35
    assert balance["net_ml"] == 215 and balance["deficit_ml"] == 410
    assert balance["maintenance_ml_per_day"] == 410
    assert balance["ongoing_losses_ml_per_day"] == 100
    with pytest.raises(NotFoundError):
        fluid_balance(store, admission_id=99)


def test_schedule_single_and_recurring_series(store: Store, clinic: dict[str, int]) -> None:
    stay = admission(store, clinic)
    series = tasks(store, stay["id"], interval_hours=8, occurrences=3)
    assert [row["scheduled_at"] for row in series] == [
        "2026-02-27T10:00:00Z",
        "2026-02-27T18:00:00Z",
        "2026-02-28T02:00:00Z",
    ]
    assert set(series[0]) == set(TreatmentTask.__annotations__)
    assert series[0]["animal_id"] == clinic["animal_id"]
    assert series[0]["assigned_role"] == "nurse"
    assert series[0]["late"] is False
    single = tasks(
        store,
        stay["id"],
        task_type="walk",
        description="garden walk",
        scheduled_at="2026-02-27T12:00:00Z",
        assigned_role="receptionist",
    )
    assert len(single) == 1 and single[0]["interval_hours"] is None
    listed = list_treatment_tasks(store, admission_id=stay["id"], status="pending")
    assert len(listed) == 4
    assert len(list_treatment_tasks(store, admission_id=stay["id"], assigned_role="nurse")) == 3
    for overrides in (
        {"task_type": "surgery"},
        {"description": "  "},
        {"assigned_role": "manager"},
        {"occurrences": 0},
        {"occurrences": 101, "interval_hours": 1},
        {"occurrences": 2},
        {"interval_hours": 169},
        {"scheduled_at": "2026-02-27T08:00:00Z"},
    ):
        with pytest.raises(ValidationError):
            tasks(store, stay["id"], **overrides)


def test_resolve_task_window_late_missed_skipped(store: Store, clinic: dict[str, int]) -> None:
    stay = admission(store, clinic)
    series = tasks(store, stay["id"], interval_hours=8, occurrences=3)
    desk = receptionist(store)
    with pytest.raises(ValidationError, match="before it is due"):
        resolve_treatment_task(
            store,
            actor=ACTOR,
            task_id=series[0]["id"],
            new_status="done",
            done_by=clinic["nurse_id"],
            at="2026-02-27T09:59:00Z",
        )
    with pytest.raises(ValidationError, match="done by is required"):
        resolve_treatment_task(
            store,
            actor=ACTOR,
            task_id=series[0]["id"],
            new_status="done",
            at="2026-02-27T10:00:00Z",
        )
    with pytest.raises(ValidationError, match="veterinarian or nurse"):
        resolve_treatment_task(
            store,
            actor=ACTOR,
            task_id=series[0]["id"],
            new_status="done",
            done_by=desk["id"],
            at="2026-02-27T10:00:00Z",
        )
    done = dict(
        resolve_treatment_task(
            store,
            actor=ACTOR,
            task_id=series[0]["id"],
            new_status="done",
            done_by=clinic["nurse_id"],
            at="2026-02-27T10:45:00Z",
        )
    )
    assert done["late"] is True and done["minutes_overdue"] == 0
    with pytest.raises(InvalidStateError, match="already done"):
        resolve_treatment_task(store, actor=ACTOR, task_id=series[0]["id"], new_status="missed")
    missed = dict(
        resolve_treatment_task(
            store,
            actor=ACTOR,
            task_id=series[1]["id"],
            new_status="missed",
            at="2026-02-27T20:00:00Z",
        )
    )
    assert missed["done_by"] is None and missed["done_at"] is None
    with pytest.raises(ValidationError, match="skip reason"):
        resolve_treatment_task(store, actor=ACTOR, task_id=series[2]["id"], new_status="skipped")
    with pytest.raises(ValidationError, match="only a skipped"):
        resolve_treatment_task(
            store,
            actor=ACTOR,
            task_id=series[2]["id"],
            new_status="missed",
            reason="forgot",
        )
    skipped = dict(
        resolve_treatment_task(
            store,
            actor=ACTOR,
            task_id=series[2]["id"],
            new_status="skipped",
            reason="animal discharged early",
            at="2026-02-28T03:00:00Z",
        )
    )
    assert skipped["skip_reason"] == "animal discharged early"
    assert get_treatment_task(store, series[0]["id"])["status"] == "done"
    with pytest.raises(NotFoundError, match="treatment task 99"):
        get_treatment_task(store, 99)


def test_overdue_and_workload_zero_rows(store: Store, clinic: dict[str, int]) -> None:
    empty = ward_workload(store, as_of="2026-02-27T12:00:00Z")
    assert [row["assigned_role"] for row in empty] == [
        "veterinarian",
        "nurse",
        "receptionist",
    ]
    assert all(row["pending"] == 0 for row in empty)
    assert set(empty[0]) == set(WardWorkload.__annotations__)
    stay = admission(store, clinic)
    series = tasks(store, stay["id"], interval_hours=8, occurrences=3)
    resolve_treatment_task(
        store,
        actor=ACTOR,
        task_id=series[0]["id"],
        new_status="done",
        done_by=clinic["nurse_id"],
        at="2026-02-27T10:00:00Z",
    )
    overdue = overdue_treatment_tasks(store, as_of="2026-02-28T12:00:00Z")
    assert [row["id"] for row in overdue] == [series[1]["id"], series[2]["id"]]
    assert (
        overdue_treatment_tasks(store, as_of="2026-02-28T12:00:00Z", assigned_role="veterinarian")
        == []
    )
    assert overdue_treatment_tasks(store, as_of="2026-02-27T10:00:00Z") == []
    workload = {
        row["assigned_role"]: row for row in ward_workload(store, as_of="2026-02-28T12:00:00Z")
    }
    assert workload["nurse"]["pending"] == 2
    assert workload["nurse"]["overdue"] == 2
    assert workload["nurse"]["done"] == 1
    assert workload["nurse"]["next_scheduled_at"] == "2026-02-27T18:00:00Z"
    assert workload["veterinarian"]["pending"] == 0
    with pytest.raises(ValidationError):
        overdue_treatment_tasks(store, assigned_role="manager")


def test_quality_checks(store: Store, clinic: dict[str, int]) -> None:
    stay = admission(store, clinic)
    prescribed = plan(store, clinic, stay["id"])
    series = tasks(store, stay["id"])
    as_of = "2026-02-27T13:30:00Z"
    # Expected 164 ml, none given: variance warning. Task 3.5 h overdue.
    variance = quality_findings(store, "fluid_plan_variance_high", as_of=as_of)
    assert [row["entity_id"] for row in variance] == [prescribed["id"]]
    overdue = quality_findings(store, "treatment_task_overdue_2h", as_of=as_of)
    assert [row["entity_id"] for row in overdue] == [series[0]["id"]]
    assert quality_findings(store, "treatment_task_overdue_2h", as_of="2026-02-27T11:30:00Z") == []
    administer(store, clinic, prescribed["id"], volume_ml=164, losses_ml=0)
    assert quality_findings(store, "fluid_plan_variance_high", as_of=as_of) == []
    # Transfer leaves the plan active on a closed admission: error.
    end_admission(
        store,
        actor=ACTOR,
        admission_id=stay["id"],
        new_status="transferred",
        reason="specialist",
        at="2026-02-28T09:00:00Z",
    )
    closed = quality_findings(store, "fluid_plan_active_closed_admission", as_of=as_of)
    assert [row["entity_id"] for row in closed] == [prescribed["id"]]
    assert "transferred" in str(closed[0]["detail"])


def test_cli_flow_and_exits(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = seeded_cli_db(tmp_path)
    ok_cli_as(
        db,
        ACTOR,
        "staff",
        "add",
        "--name",
        "Alan",
        "--role",
        "nurse",
        "--email",
        "alan@example.com",
    )
    ok_cli_as(
        db, ACTOR, "ward-cage", "add", "--name", "Ward 1", "--kind", "standard", "--capacity", "2"
    )
    ok_cli_as(
        db,
        ACTOR,
        "admission",
        "admit",
        "--animal-id",
        "1",
        "--cage-id",
        "1",
        "--attending-vet-id",
        "1",
        "--reason",
        "vomiting",
        "--admitted-at",
        ADMITTED,
    )
    prescribed = ok_json_as(
        db,
        "grace",
        capsys,
        "fluid-plan",
        "prescribe",
        "--admission-id",
        "1",
        "--prescribed-by",
        "1",
        "--fluid-type",
        "lactated_ringers",
        "--rate-ml-per-kg-hr-tenths",
        "50",
        "--weight-kg-tenths",
        "82",
        "--dehydration-percent",
        "5",
        "--started-at",
        STARTED,
    )
    assert isinstance(prescribed, dict) and prescribed["deficit_ml"] == 410
    ok_cli_as(
        db,
        ACTOR,
        "fluid-plan",
        "administer",
        "1",
        "--recorded-by",
        "2",
        "--volume-ml",
        "82",
        "--recorded-at",
        "2026-02-27T11:30:00Z",
    )
    balance = ok_json_as(db, ACTOR, capsys, "fluid-plan", "balance", "--admission-id", "1")
    assert isinstance(balance, dict) and balance["administered_ml"] == 82
    scheduled = ok_json_as(
        db,
        ACTOR,
        capsys,
        "treatment-task",
        "schedule",
        "--admission-id",
        "1",
        "--task-type",
        "feeding",
        "--description",
        "small meal",
        "--scheduled-at",
        "2026-02-27T12:00:00Z",
        "--interval-hours",
        "6",
        "--occurrences",
        "2",
    )
    assert isinstance(scheduled, list) and len(scheduled) == 2
    ok_cli_as(
        db, ACTOR, "treatment-task", "done", "1", "--done-by", "2", "--at", "2026-02-27T12:10:00Z"
    )
    overdue = ok_json_as(
        db, ACTOR, capsys, "treatment-task", "overdue", "--as-of", "2026-02-28T12:00:00Z"
    )
    assert isinstance(overdue, list) and len(overdue) == 1
    workload = ok_json_as(
        db, ACTOR, capsys, "treatment-task", "workload", "--as-of", "2026-02-28T12:00:00Z"
    )
    assert isinstance(workload, list) and len(workload) == 3
    code, err = err_cli_as(db, ACTOR, capsys, "fluid-plan", "show", "99")
    assert code == 1 and "does not exist" in err
    code, err = err_cli_as(
        db,
        ACTOR,
        capsys,
        "fluid-plan",
        "prescribe",
        "--admission-id",
        "1",
        "--prescribed-by",
        "2",
        "--fluid-type",
        "other",
        "--rate-ml-per-kg-hr-tenths",
        "10",
        "--weight-kg-tenths",
        "82",
    )
    assert code == 2 and "not a veterinarian" in err
    with pytest.raises(SystemExit) as exit_info:
        err_cli_as(db, ACTOR, capsys, "treatment-task", "skip", "2")
    assert exit_info.value.code == 2  # argparse: --reason is required


def test_strict_permissions(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = seeded_cli_db(tmp_path)
    ok_cli_as(db, "root", "actor", "add", "--name", "root", "--role", "admin")
    ok_cli_as(db, "root", "actor", "add", "--name", "grace", "--role", "veterinarian")
    ok_cli_as(db, "root", "actor", "add", "--name", "alan", "--role", "nurse")
    ok_cli_as(db, "root", "actor", "add", "--name", "reception", "--role", "receptionist")
    ok_cli_as(
        db,
        ACTOR,
        "staff",
        "add",
        "--name",
        "Alan",
        "--role",
        "nurse",
        "--email",
        "alan@example.com",
    )
    ok_cli_as(
        db, ACTOR, "ward-cage", "add", "--name", "Ward 1", "--kind", "standard", "--capacity", "2"
    )
    ok_cli_as(
        db,
        ACTOR,
        "admission",
        "admit",
        "--animal-id",
        "1",
        "--cage-id",
        "1",
        "--attending-vet-id",
        "1",
        "--reason",
        "vomiting",
        "--admitted-at",
        ADMITTED,
    )
    ok_cli_as(db, "root", "settings", "strict-actor", "--on")
    prescribe = (
        "fluid-plan",
        "prescribe",
        "--admission-id",
        "1",
        "--prescribed-by",
        "1",
        "--fluid-type",
        "other",
        "--rate-ml-per-kg-hr-tenths",
        "10",
        "--weight-kg-tenths",
        "82",
        "--started-at",
        STARTED,
    )
    code, _ = err_cli_as(db, "alan", capsys, *prescribe)
    assert code == 1
    code, _ = err_cli_as(db, "reception", capsys, *prescribe)
    assert code == 1
    ok_cli_as(db, "grace", *prescribe)
    ok_cli_as(
        db,
        "alan",
        "fluid-plan",
        "administer",
        "1",
        "--recorded-by",
        "2",
        "--volume-ml",
        "10",
        "--recorded-at",
        "2026-02-27T10:30:00Z",
    )
    code, _ = err_cli_as(
        db,
        "reception",
        capsys,
        "treatment-task",
        "schedule",
        "--admission-id",
        "1",
        "--task-type",
        "walk",
        "--description",
        "walk",
        "--scheduled-at",
        "2026-02-27T12:00:00Z",
    )
    assert code == 1
    ok_cli_as(
        db,
        "alan",
        "treatment-task",
        "schedule",
        "--admission-id",
        "1",
        "--task-type",
        "walk",
        "--description",
        "walk",
        "--scheduled-at",
        "2026-02-27T12:00:00Z",
    )
    # Reads stay open to any registered actor.
    ok_cli_as(db, "reception", "fluid-plan", "list", "--admission-id", "1")
    ok_cli_as(db, "reception", "treatment-task", "workload")


def test_export_health_and_migration_45(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    stay = admission(store, clinic)
    prescribed = plan(store, clinic, stay["id"])
    administer(store, clinic, prescribed["id"])
    tasks(store, stay["id"])
    assert store.schema_version == 45
    health = health_report(store)
    assert health["status"] == "ok"
    assert health["counts"]["fluid_plans"] == 1
    assert health["counts"]["fluid_administrations"] == 1
    assert health["counts"]["treatment_tasks"] == 1
    assert_export_only(store, tmp_path, ("fluid_plans", "fluid_administrations", "treatment_tasks"))
    path = tmp_path / "old.db"
    seed_legacy_owner(database_at_schema(path, 44))
    with Store(path) as upgraded:
        assert upgraded.schema_version == 45
        assert {
            "fluid_plans",
            "fluid_administrations",
            "treatment_tasks",
        } <= table_names(upgraded)
        # CHECKs mirror the domain rules even for raw writes.
        with pytest.raises(Exception, match="CHECK"):
            raw_sql(
                upgraded,
                "INSERT INTO fluid_plans (admission_id, animal_id, prescribed_by,"
                " fluid_type, rate_ml_per_kg_hr_tenths, weight_kg_tenths,"
                " started_at, status, created_by, created_at)"
                " VALUES (1, 1, 1, 'other', 10, 82, 't', 'stopped', 'x', 't')",
            )
        with pytest.raises(Exception, match="CHECK"):
            raw_sql(
                upgraded,
                "INSERT INTO treatment_tasks (admission_id, animal_id, task_type,"
                " description, scheduled_at, assigned_role, status, created_by,"
                " created_at) VALUES (1, 1, 'walk', 'w', 't', 'nurse', 'done',"
                " 'x', 't')",
            )


def test_second_animal_plan_is_derived_not_named(store: Store, clinic: dict[str, int]) -> None:
    """The plan's animal comes from the admission, never the caller."""
    other = create_second_animal(store, clinic)
    cage = create_ward_cage(store, actor=ACTOR, name="Ward 2", kind="standard", capacity=1)
    stay = admit_animal(
        store,
        actor=ACTOR,
        animal_id=int(other["id"]),
        cage_id=cage["id"],
        attending_vet_id=clinic["veterinarian_id"],
        reason="observation",
        admitted_at=ADMITTED,
    )
    prescribed = plan(store, clinic, stay["id"])
    assert prescribed["animal_id"] == other["id"]
    assert prescribed["animal_name"] == "Miso"
