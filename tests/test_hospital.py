"""Inpatient hospitalisation: cages, admissions, charts, fluids, discharge."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    ACTOR,
    assert_export_only,
    create_inactive_veterinarian,
    create_second_animal,
    database_at_schema,
    err_cli_as,
    ok_cli_as,
    ok_json_as,
    seed_cli_clinic,
    seed_legacy_owner,
    table_names,
)
from vetora.branches import create_branch, deactivate_branch
from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from vetora.health import health_report
from vetora.hospital import (
    admit_animal,
    create_ward_cage,
    get_admission,
    get_ward_cage,
    list_admissions,
    list_ward_cages,
)
from vetora.hospital_fluids import list_fluid_orders, start_fluid_order, stop_fluid_order
from vetora.hospital_lifecycle import (
    change_admission_status,
    discharge_admission,
    end_admission,
    get_discharge_summary,
)
from vetora.hospital_observations import list_observations, observation_trend, record_observation
from vetora.hospital_reporting import overdue_admissions, ward_census
from vetora.registry import create_staff
from vetora.results_hospital import (
    Admission,
    CensusRow,
    DischargeSummary,
    FluidOrder,
    ObservationChart,
    OverdueAdmission,
    WardCage,
)
from vetora.store import Store
from vetora.transfer import export_entity
from vetora.transfer_import import import_entity

ADMITTED = "2026-02-27T09:00:00Z"


def make_cage(store: Store, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "name": "Ward 1",
        "kind": "standard",
        "capacity": 2,
        **overrides,
    }
    return dict(create_ward_cage(store, **values))


def admit(store: Store, clinic: dict[str, int], cage_id: int, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "cage_id": cage_id,
        "attending_vet_id": clinic["veterinarian_id"],
        "reason": "vomiting",
        "admitted_at": ADMITTED,
        **overrides,
    }
    return dict(admit_animal(store, **values))


def observe(store: Store, clinic: dict[str, int], admission_id: int, **kw: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "admission_id": admission_id,
        "recorded_by": clinic["nurse_id"],
        "recorded_at": "2026-02-27T10:00:00Z",
        "temperature_c": "38.5",
        "heart_rate": 110,
        "pain_score": 4,
        **kw,
    }
    return dict(record_observation(store, **values))


def fluid(store: Store, clinic: dict[str, int], admission_id: int, **kw: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "admission_id": admission_id,
        "fluid_type": "lactated_ringers",
        "rate_ml_per_hour": 50,
        "ordered_by": clinic["veterinarian_id"],
        "starts_at": "2026-02-27T09:30:00Z",
        **kw,
    }
    return dict(start_fluid_order(store, **values))


def discharge(store: Store, clinic: dict[str, int], admission_id: int, **kw: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "admission_id": admission_id,
        "summary": "Recovered, eating well",
        "discharged_by": clinic["veterinarian_id"],
        "at": "2026-02-28T09:00:00Z",
        **kw,
    }
    return dict(discharge_admission(store, **values))


def north_vet(store: Store) -> dict[str, Any]:
    """A second branch with its own veterinarian, for branch rules."""
    create_branch(store, actor=ACTOR, code="NORTH", name="North")
    return dict(
        create_staff(
            store,
            actor=ACTOR,
            full_name="Nora North",
            role="veterinarian",
            email="nora@north.example.com",
            branch="NORTH",
        )
    )


def stop(store: Store, clinic: dict[str, int], order_id: int, **kw: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "fluid_order_id": order_id,
        "stopped_by": clinic["nurse_id"],
        "at": "2026-02-27T13:30:00Z",
        **kw,
    }
    return dict(stop_fluid_order(store, **values))


def test_cage_rules_and_listing(store: Store, clinic: dict[str, int]) -> None:
    cage = make_cage(store)
    assert cage["branch_code"] == "MAIN" and cage["active"] is True
    with pytest.raises(ConflictError, match="already has a ward cage"):
        make_cage(store)
    create_branch(store, actor=ACTOR, code="NORTH", name="North")
    north = make_cage(store, branch="NORTH")
    assert north["branch_code"] == "NORTH"
    assert [c["name"] for c in list_ward_cages(store, branch="NORTH")] == ["Ward 1"]
    make_cage(store, name="Iso 1", kind="isolation", capacity=1, active=False)
    assert [c["name"] for c in list_ward_cages(store, kind="isolation", active_only=True)] == []
    assert len(list_ward_cages(store, kind="isolation")) == 1
    for overrides in (
        {"name": "X", "kind": "luxury"},
        {"name": "X", "capacity": 0},
        {"name": "X", "capacity": 21},
        {"name": "X", "kind": "isolation", "capacity": 2},
        {"name": "X", "max_weight_grams": 0},
        {"name": "X", "active": "yes"},
    ):
        with pytest.raises(ValidationError):
            make_cage(store, **overrides)
    with pytest.raises(NotFoundError, match="ward cage 99"):
        get_ward_cage(store, 99)


def test_admission_capacity_isolation_and_one_open(store: Store, clinic: dict[str, int]) -> None:
    cage = make_cage(store, capacity=1)
    first = admit(store, clinic, cage["id"], estimated_discharge_on="2026-03-01")
    assert first["status"] == "admitted" and first["contagious"] is False
    other = create_second_animal(store, clinic)
    with pytest.raises(ConflictError, match="is full"):
        admit(store, clinic, cage["id"], animal_id=other["id"])
    spare = make_cage(store, name="Ward 2")
    with pytest.raises(ConflictError, match="already has admission"):
        admit(store, clinic, spare["id"])
    discharge(store, clinic, first["id"])
    assert get_admission(store, first["id"])["length_of_stay_hours"] == 24
    # Half-open by discharge: admission at the discharge instant fits.
    second = admit(
        store, clinic, cage["id"], animal_id=other["id"], admitted_at="2026-02-28T09:00:00Z"
    )
    assert second["animal_name"] == "Miso"
    with pytest.raises(ConflictError, match="already has admission"):
        admit(store, clinic, spare["id"], animal_id=other["id"], admitted_at="2026-02-27T12:00:00Z")
    iso = make_cage(store, name="Iso 1", kind="isolation", capacity=1)
    with pytest.raises(ValidationError, match="reserved for contagious"):
        admit(store, clinic, iso["id"], admitted_at="2026-03-01T09:00:00Z")
    with pytest.raises(ValidationError, match="needs an isolation cage"):
        admit(store, clinic, spare["id"], contagious=True, admitted_at="2026-03-01T09:00:00Z")
    contagious = admit(
        store, clinic, iso["id"], contagious=True, admitted_at="2026-03-01T09:00:00Z"
    )
    assert contagious["cage_kind"] == "isolation" and contagious["contagious"] is True
    assert [a["id"] for a in list_admissions(store, status="admitted")] == [
        second["id"],
        contagious["id"],
    ]


def test_admission_guards(store: Store, clinic: dict[str, int]) -> None:
    cage = make_cage(store, max_weight_grams=5000)
    with pytest.raises(ValidationError, match="over ward cage"):
        admit(store, clinic, cage["id"])
    unweighed = create_second_animal(store, clinic)
    with pytest.raises(ValidationError, match="no recorded weight"):
        admit(store, clinic, cage["id"], animal_id=unweighed["id"])
    roomy = make_cage(store, name="Ward 2", active=False)
    with pytest.raises(InvalidStateError, match="is inactive"):
        admit(store, clinic, roomy["id"])
    roomy = make_cage(store, name="Ward 3")
    with pytest.raises(ValidationError, match="not a veterinarian"):
        admit(store, clinic, roomy["id"], attending_vet_id=clinic["nurse_id"])
    former = create_inactive_veterinarian(store)
    with pytest.raises(InvalidStateError, match="is inactive"):
        admit(store, clinic, roomy["id"], attending_vet_id=former["id"])
    vet_north = north_vet(store)
    with pytest.raises(ValidationError, match="based at branch NORTH"):
        admit(store, clinic, roomy["id"], attending_vet_id=vet_north["id"])
    with pytest.raises(ValidationError, match="must not be in the future"):
        admit(store, clinic, roomy["id"], admitted_at="2999-01-01T09:00:00Z")
    with pytest.raises(ValidationError, match="must not be before admission"):
        admit(store, clinic, roomy["id"], estimated_discharge_on="2026-02-26")
    with pytest.raises(ValidationError, match="contagious must be"):
        admit(store, clinic, roomy["id"], contagious="yes")


def test_observation_window_bounds_and_trend(store: Store, clinic: dict[str, int]) -> None:
    admission = admit(store, clinic, make_cage(store)["id"])
    chart = observe(store, clinic, admission["id"], appetite="reduced", mentation="quiet")
    assert chart["temperature_tenths"] == 385 and chart["temperature_c"] == "38.5"
    observe(
        store,
        clinic,
        admission["id"],
        recorded_at="2026-02-27T14:00:00Z",
        temperature_c="39.1",
        heart_rate=130,
        respiratory_rate=24,
        pain_score=2,
    )
    trend = observation_trend(store, admission_id=admission["id"])
    assert trend["observations"] == 2
    assert trend["temperature_c"] == {
        "first": "38.5",
        "latest": "39.1",
        "min": "38.5",
        "max": "39.1",
        "avg": 38.8,
        "count": 2,
    }
    assert trend["pain_score"]["latest"] == 2
    assert trend["latest_recorded_at"] == "2026-02-27T14:00:00Z"
    assert [c["heart_rate"] for c in list_observations(store, admission_id=admission["id"])] == [
        110,
        130,
    ]
    for overrides in (
        {"recorded_at": "2026-02-27T08:00:00Z"},
        {"recorded_at": "2999-01-01T09:00:00Z"},
        {"heart_rate": 301},
        {"respiratory_rate": 1},
        {"pain_score": 11},
        {"temperature_c": "46.0"},
        {"temperature_c": "38.55"},
        {"appetite": "hungry"},
        {"mentation": "sleepy"},
        {"temperature_c": None, "heart_rate": None, "pain_score": None},
    ):
        with pytest.raises(ValidationError):
            observe(store, clinic, admission["id"], **overrides)
    inactive = create_staff(
        store,
        actor=ACTOR,
        full_name="Former Nurse",
        role="nurse",
        email="former-nurse@example.com",
        active=False,
    )
    with pytest.raises(InvalidStateError, match="is inactive"):
        observe(store, clinic, admission["id"], recorded_by=inactive["id"])
    discharge(store, clinic, admission["id"])
    with pytest.raises(InvalidStateError, match="no longer in the ward"):
        observe(store, clinic, admission["id"], recorded_at="2026-02-28T10:00:00Z")


def test_fluid_overlap_volume_and_stop(store: Store, clinic: dict[str, int]) -> None:
    admission = admit(store, clinic, make_cage(store)["id"])
    order = fluid(store, clinic, admission["id"], ends_at="2026-02-27T13:30:00Z")
    assert order["total_ml"] == 200.0  # 50 ml/h for the planned 4 hours
    with pytest.raises(ConflictError, match="already runs lactated_ringers"):
        fluid(store, clinic, admission["id"], starts_at="2026-02-27T12:00:00Z")
    saline = fluid(store, clinic, admission["id"], fluid_type="normal_saline", rate_ml_per_hour=25)
    stopped = stop_fluid_order(
        store,
        actor=ACTOR,
        fluid_order_id=saline["id"],
        stopped_by=clinic["nurse_id"],
        at="2026-02-27T11:30:00Z",
    )
    assert stopped["status"] == "stopped" and stopped["total_ml"] == 50.0
    # Half-open: the same type may restart at the stop instant.
    restarted = fluid(
        store,
        clinic,
        admission["id"],
        fluid_type="normal_saline",
        starts_at="2026-02-27T11:30:00Z",
    )
    completed = stop_fluid_order(
        store,
        actor=ACTOR,
        fluid_order_id=restarted["id"],
        stopped_by=clinic["nurse_id"],
        at="2026-02-27T12:30:00Z",
        completed=True,
    )
    assert completed["status"] == "completed"
    with pytest.raises(InvalidStateError, match="already completed"):
        stop_fluid_order(
            store, actor=ACTOR, fluid_order_id=restarted["id"], stopped_by=clinic["nurse_id"]
        )
    with pytest.raises(ValidationError, match="completed must be"):
        stop(store, clinic, order["id"], completed="yes")
    with pytest.raises(ValidationError, match="must not be in the future"):
        stop(store, clinic, order["id"], at="2999-01-01T09:00:00Z")
    with pytest.raises(ValidationError, match="must not be before the fluid order"):
        stop_fluid_order(
            store,
            actor=ACTOR,
            fluid_order_id=order["id"],
            stopped_by=clinic["nurse_id"],
            at="2026-02-27T09:00:00Z",
        )
    for overrides in (
        {"fluid_type": "tap_water"},
        {"rate_ml_per_hour": 0},
        {"rate_ml_per_hour": 2001},
        {"ordered_by": clinic["nurse_id"]},
        {"starts_at": "2026-02-27T08:00:00Z"},
        {"starts_at": "2999-01-01T09:00:00Z"},
        {"ends_at": "2026-02-27T09:30:00Z"},
    ):
        with pytest.raises(ValidationError):
            fluid(store, clinic, admission["id"], **{"fluid_type": "plasma", **overrides})
    assert [o["status"] for o in list_fluid_orders(store, admission_id=admission["id"])] == [
        "active",
        "stopped",
        "completed",
    ]
    assert len(list_fluid_orders(store, admission_id=admission["id"], status="active")) == 1


def test_discharge_gating_transitions_and_terminal_exits(
    store: Store, clinic: dict[str, int]
) -> None:
    admission = admit(store, clinic, make_cage(store)["id"])
    for target in ("stable", "critical", "stable"):
        moved = change_admission_status(
            store, actor=ACTOR, admission_id=admission["id"], new_status=target
        )
        assert moved["status"] == target
    with pytest.raises(InvalidStateError, match="cannot become stable"):
        change_admission_status(
            store, actor=ACTOR, admission_id=admission["id"], new_status="stable"
        )
    with pytest.raises(ValidationError, match="status must be one of"):
        change_admission_status(
            store, actor=ACTOR, admission_id=admission["id"], new_status="discharged"
        )
    order = fluid(store, clinic, admission["id"])
    with pytest.raises(InvalidStateError, match="active fluid order"):
        discharge(store, clinic, admission["id"])
    stop(store, clinic, order["id"])
    with pytest.raises(ValidationError, match="must not be in the future"):
        discharge(store, clinic, admission["id"], at="2999-01-01T09:00:00Z")
    with pytest.raises(ValidationError, match="must not be before admission"):
        discharge(store, clinic, admission["id"], at="2026-02-27T08:00:00Z")
    with pytest.raises(ValidationError, match="follow up on must not be before"):
        discharge(store, clinic, admission["id"], follow_up_on="2026-02-27")
    with pytest.raises(ValidationError, match="not a veterinarian"):
        discharge(store, clinic, admission["id"], discharged_by=clinic["nurse_id"])
    with pytest.raises(NotFoundError, match="has no discharge summary"):
        get_discharge_summary(store, admission_id=admission["id"])
    done = discharge(
        store, clinic, admission["id"], medications="omeprazole", follow_up_on="2026-03-07"
    )
    assert done["status"] == "discharged" and done["length_of_stay_hours"] == 24
    summary = get_discharge_summary(store, admission_id=admission["id"])
    assert summary["medications"] == "omeprazole" and summary["follow_up_on"] == "2026-03-07"
    with pytest.raises(InvalidStateError, match="no longer in the ward"):
        discharge(store, clinic, admission["id"])
    with pytest.raises(InvalidStateError, match="cannot become critical"):
        change_admission_status(
            store, actor=ACTOR, admission_id=admission["id"], new_status="critical"
        )
    other = create_second_animal(store, clinic)
    transferred = admit(store, clinic, make_cage(store, name="Ward 2")["id"], animal_id=other["id"])
    ended = end_admission(
        store,
        actor=ACTOR,
        admission_id=transferred["id"],
        new_status="transferred",
        reason="needs specialist surgery",
        at="2026-02-27T18:00:00Z",
    )
    assert (
        ended["status"] == "transferred" and ended["outcome_reason"] == "needs specialist surgery"
    )
    assert ended["length_of_stay_hours"] == 9
    with pytest.raises(ValidationError, match="reason must not be blank"):
        end_admission(
            store, actor=ACTOR, admission_id=transferred["id"], new_status="deceased", reason=" "
        )
    with pytest.raises(ValidationError, match="status must be one of"):
        end_admission(
            store, actor=ACTOR, admission_id=transferred["id"], new_status="stable", reason="x"
        )


def test_census_overdue_and_branch_guard(store: Store, clinic: dict[str, int]) -> None:
    ward = make_cage(store, capacity=2)
    iso = make_cage(store, name="Iso 1", kind="isolation", capacity=1)
    first = admit(store, clinic, ward["id"], estimated_discharge_on="2026-03-01")
    other = create_second_animal(store, clinic)
    admit(store, clinic, iso["id"], animal_id=other["id"], contagious=True)
    change_admission_status(store, actor=ACTOR, admission_id=first["id"], new_status="critical")
    census = {(row["branch_code"], row["kind"]): row for row in ward_census(store)}
    assert census[("MAIN", "standard")]["occupied"] == 1
    assert census[("MAIN", "standard")]["available"] == 1
    assert census[("MAIN", "standard")]["critical"] == 1
    assert census[("MAIN", "isolation")]["available"] == 0
    assert ward_census(store, branch="MAIN") == ward_census(store)
    assert overdue_admissions(store, as_of="2026-03-01") == []
    overdue = overdue_admissions(store, as_of="2026-03-03")
    assert [row["days_overdue"] for row in overdue] == [2]
    vet_north = north_vet(store)
    north_cage = make_cage(store, name="North Ward", branch="NORTH")
    north_animal = create_second_animal(store, clinic)
    north_admission = admit(
        store,
        clinic,
        north_cage["id"],
        animal_id=north_animal["id"],
        attending_vet_id=vet_north["id"],
        admitted_at="2026-03-05T09:00:00Z",
    )
    with pytest.raises(InvalidStateError, match="open admission"):
        deactivate_branch(store, actor=ACTOR, ref="NORTH")
    end_admission(
        store,
        actor=ACTOR,
        admission_id=north_admission["id"],
        new_status="deceased",
        reason="cardiac arrest",
        at="2026-03-05T12:00:00Z",
    )
    assert deactivate_branch(store, actor=ACTOR, ref="NORTH")["status"] == "inactive"


def test_result_shapes_health_and_transfer(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    cage = make_cage(store)
    admission = admit(store, clinic, cage["id"], estimated_discharge_on="2026-03-01")
    chart = observe(store, clinic, admission["id"])
    order = fluid(store, clinic, admission["id"])
    stop(store, clinic, order["id"])
    discharge(store, clinic, admission["id"])
    assert set(cage) == set(WardCage.__annotations__)
    assert set(get_admission(store, admission["id"])) == set(Admission.__annotations__)
    assert set(chart) == set(ObservationChart.__annotations__)
    assert set(order) == set(FluidOrder.__annotations__)
    assert set(get_discharge_summary(store, admission_id=admission["id"])) == set(
        DischargeSummary.__annotations__
    )
    assert set(ward_census(store)[0]) == set(CensusRow.__annotations__)
    readmitted = admit(
        store,
        clinic,
        cage["id"],
        admitted_at="2026-03-02T09:00:00Z",
        estimated_discharge_on="2026-03-03",
    )
    overdue = overdue_admissions(store, as_of="2026-03-05")
    assert overdue[0]["id"] == readmitted["id"]
    assert set(overdue[0]) == set(OverdueAdmission.__annotations__)
    counts = health_report(store)["counts"]
    assert counts["ward_cages"] == 1 and counts["admissions"] == 2
    assert counts["observation_charts"] == 1 and counts["fluid_orders"] == 1
    assert counts["discharge_summaries"] == 1
    # Export-only entities each carry rows; admissions has two, so check singly.
    assert_export_only(
        store, tmp_path, ("observation_charts", "fluid_orders", "discharge_summaries")
    )
    out = tmp_path / "admissions.json"
    assert (
        export_entity(store, entity="admissions", export_format="json", out_path=str(out))["rows"]
        == 2
    )
    with pytest.raises(ValidationError, match="not importable"):
        import_entity(
            store, actor=ACTOR, entity="admissions", import_format="json", in_path=str(out)
        )
    export_entity(
        store, entity="ward_cages", export_format="json", out_path=str(tmp_path / "ward_cages.json")
    )
    with Store(tmp_path / "fresh.db") as fresh:
        imported = import_entity(
            fresh,
            actor=ACTOR,
            entity="ward_cages",
            import_format="json",
            in_path=str(tmp_path / "ward_cages.json"),
        )
        assert imported["imported"] == 1
        assert list_ward_cages(fresh)[0]["name"] == "Ward 1"
    audit = store.connection.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity IN"
        " ('ward_cage', 'admission', 'fluid_order', 'discharge_summary')"
    ).fetchone()[0]
    assert audit >= 8


def test_cli_hospital_json_and_exit_codes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "clinic.db"
    seed_cli_clinic(db, animal_weight_grams=8200)
    ok_cli_as(
        db, ACTOR, "ward-cage", "add", "--name", "Ward 1", "--kind", "standard", "--capacity", "2"
    )
    admitted = ok_json_as(
        db,
        ACTOR,
        capsys,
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
        "2026-02-27T09:00:00Z",
        "--estimated-discharge-on",
        "2026-03-01",
    )
    assert isinstance(admitted, dict) and admitted["status"] == "admitted"
    record_argv = ("observation", "record", "--admission-id", "1", "--recorded-by", "1")
    chart = ok_json_as(
        db,
        ACTOR,
        capsys,
        *record_argv,
        "--recorded-at",
        "2026-02-27T10:00:00Z",
        "--temperature-c",
        "38.5",
        "--heart-rate",
        "110",
        "--pain-score",
        "4",
    )
    assert isinstance(chart, dict) and chart["temperature_c"] == "38.5"
    ok_cli_as(
        db,
        ACTOR,
        "fluid-order",
        "start",
        "--admission-id",
        "1",
        "--fluid-type",
        "lactated_ringers",
        "--rate-ml-per-hour",
        "50",
        "--ordered-by",
        "1",
        "--starts-at",
        "2026-02-27T09:30:00Z",
    )
    code, err = err_cli_as(
        db,
        ACTOR,
        capsys,
        "admission",
        "discharge",
        "1",
        "--summary",
        "Well",
        "--discharged-by",
        "1",
    )
    assert code == 1 and "active fluid" in err
    ok_cli_as(
        db, ACTOR, "fluid-order", "stop", "1", "--stopped-by", "1", "--at", "2026-02-27T13:30:00Z"
    )
    ok_cli_as(db, ACTOR, "admission", "status", "1", "--status", "stable")
    census = ok_json_as(db, ACTOR, capsys, "ward-cage", "census")
    assert census == [
        {
            "available": 1,
            "branch_code": "MAIN",
            "cages": 1,
            "capacity": 2,
            "critical": 0,
            "kind": "standard",
            "occupied": 1,
        }
    ]
    overdue = ok_json_as(db, ACTOR, capsys, "admission", "overdue", "--as-of", "2026-03-03")
    assert isinstance(overdue, list) and overdue[0]["days_overdue"] == 2
    ok_cli_as(
        db,
        ACTOR,
        "admission",
        "discharge",
        "1",
        "--summary",
        "Recovered",
        "--discharged-by",
        "1",
        "--at",
        "2026-02-28T09:00:00Z",
        "--follow-up-on",
        "2026-03-07",
    )
    summary = ok_json_as(db, ACTOR, capsys, "discharge-summary", "show", "1")
    assert isinstance(summary, dict) and summary["summary"] == "Recovered"
    assert json.loads(json.dumps(summary)) == summary
    code, err = err_cli_as(db, ACTOR, capsys, "admission", "show", "99")
    assert code == 1 and "does not exist" in err
    code, err = err_cli_as(db, ACTOR, capsys, *record_argv, "--pain-score", "99")
    assert code == 2 and "pain_score" in err


def test_migration_30_upgrades_a_schema_29_database(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    connection = database_at_schema(path, 29)
    seed_legacy_owner(connection)
    with Store(path) as upgraded:
        assert upgraded.schema_version == 38
        hospital_tables = set(
            "ward_cages admissions observation_charts fluid_orders discharge_summaries".split()
        )
        assert hospital_tables <= table_names(upgraded)
        owner = upgraded.connection.execute("SELECT full_name FROM owners WHERE id = 1").fetchone()
        assert owner[0] == "Ada"
        assert health_report(upgraded)["counts"]["admissions"] == 0
