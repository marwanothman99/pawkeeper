"""Chronic conditions, monitoring, medication adherence and flares."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from conftest import (
    ACTOR,
    create_inactive_veterinarian,
    create_second_animal,
    database_at_schema,
    err_cli_as,
    ok_json_as,
    seed_cli_clinic,
)
from vetora.chronic import (
    change_condition_status,
    conditions_review_due,
    create_condition,
    get_condition,
    list_conditions,
    review_condition,
)
from vetora.chronic_adherence import adherence_report, log_adherence
from vetora.chronic_medication import (
    change_schedule_status,
    create_schedule,
    get_schedule,
    list_schedules,
)
from vetora.chronic_monitoring import (
    end_flare,
    list_flares,
    list_readings,
    record_reading,
    start_flare,
)
from vetora.chronic_reporting import chronic_summary, condition_detail
from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from vetora.health import health_report
from vetora.inventory import create_medicine
from vetora.lab import order_lab_test
from vetora.results_chronic import (
    AdherenceLog,
    AdherenceReport,
    ChronicCondition,
    ChronicConditionDetail,
    ChronicSummary,
    ConditionSummary,
    FlareEpisode,
    MedicationSchedule,
    MonitoringReading,
    ReviewDueCondition,
)
from vetora.store import Store
from vetora.transfer import export_entity
from vetora.transfer_import import import_entity

TARGET = {
    "target_metric": "glucose",
    "target_unit": "mmol/L",
    "target_low_milli": 4500,
    "target_high_milli": 12000,
}


def make_condition(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "condition_code": "diabetes",
        "diagnosed_on": "2026-02-01",
        "diagnosed_by": clinic["veterinarian_id"],
        "review_interval_days": 30,
        **TARGET,
        **overrides,
    }
    return dict(create_condition(store, **values))


def make_reading(store: Store, condition_id: int, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "condition_id": condition_id,
        "metric": "glucose",
        "value_milli": 8000,
        "unit": "mmol/L",
        "recorded_by": "owner",
        "recorded_at": "2026-02-10T08:00:00Z",
        "source": "home",
        **overrides,
    }
    return dict(record_reading(store, **values))


def make_schedule(store: Store, clinic: dict[str, int], condition_id: int, **kw: Any) -> dict:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "condition_id": condition_id,
        "drug_name": "insulin",
        "dose_text": "2 units",
        "frequency_per_day": 2,
        "starts_on": "2026-02-01",
        "prescribed_by": clinic["veterinarian_id"],
        **kw,
    }
    return dict(create_schedule(store, **values))


def log_day(store: Store, schedule_id: int, due_on: str, taken: bool) -> dict[str, Any]:
    return dict(
        log_adherence(
            store,
            actor=ACTOR,
            schedule_id=schedule_id,
            due_on=due_on,
            taken=taken,
            recorded_by="owner",
        )
    )


def test_condition_creation_and_target_rules(store: Store, clinic: dict[str, int]) -> None:
    condition = make_condition(store, clinic, stage="  stable  ", notes="curve monthly")
    assert condition["animal_name"] == "Biscuit"
    assert condition["diagnosed_by_name"] == "Grace Hopper"
    assert condition["stage"] == "stable" and condition["status"] == "active"
    # Next review defaults to diagnosed + interval.
    assert condition["next_review_on"] == "2026-03-03"
    assert [c["id"] for c in list_conditions(store, animal_id=clinic["animal_id"])] == [1]
    assert list_conditions(store, status="remission") == []
    # One open condition per animal/code/label.
    with pytest.raises(ConflictError, match="already has an open diabetes"):
        make_condition(store, clinic)
    labelled = make_condition(store, clinic, condition_code="arthritis", label="left hip")
    make_condition(store, clinic, condition_code="arthritis", label="right hip")
    assert labelled["label"] == "left hip"
    for overrides in (
        {"condition_code": "other"},  # other needs a label
        {"condition_code": "mystery"},
        {"diagnosed_on": "2999-01-01"},
        {"diagnosed_on": "01/02/2026"},
        {"review_interval_days": 0},
        {"review_interval_days": True},
        {"next_review_on": "2026-01-01"},  # before diagnosis
        {"target_low_milli": 12000},  # low must be below high
        {"target_low_milli": 0},  # glucose must be positive
        {"target_unit": "kg"},  # unit not allowed for glucose
        {"target_metric": "glucose", "target_unit": None},  # all-or-none
        {"target_low_milli": None, "target_high_milli": None},
        {"actor": " "},
    ):
        with pytest.raises(ValidationError):
            make_condition(store, clinic, **{"condition_code": "ckd", **overrides})
    with pytest.raises(ValidationError, match="not a veterinarian"):
        make_condition(store, clinic, condition_code="ckd", diagnosed_by=clinic["nurse_id"])
    inactive = create_inactive_veterinarian(store)
    with pytest.raises(InvalidStateError, match="inactive"):
        make_condition(store, clinic, condition_code="ckd", diagnosed_by=inactive["id"])
    with pytest.raises(NotFoundError, match="animal 999"):
        make_condition(store, clinic, animal_id=999)
    with pytest.raises(NotFoundError, match="chronic condition 999"):
        get_condition(store, 999)
    with pytest.raises(ValidationError, match="limit"):
        list_conditions(store, limit=0)
    with pytest.raises(ValidationError, match="status must be one of"):
        list_conditions(store, status="cured")


def test_readings_in_target_and_unit_rules(store: Store, clinic: dict[str, int]) -> None:
    condition = make_condition(store, clinic)
    inside = make_reading(store, condition["id"])
    assert inside["in_target"] is True and inside["source"] == "home"
    high = make_reading(
        store, condition["id"], value_milli=15000, recorded_at="2026-02-11T08:00:00Z"
    )
    low_edge = make_reading(
        store, condition["id"], value_milli=4500, recorded_at="2026-02-12T08:00:00Z"
    )
    assert high["in_target"] is False and low_edge["in_target"] is True
    # A different unit or metric is never judged against the range.
    other_unit = make_reading(
        store,
        condition["id"],
        value_milli=144000,
        unit="mg/dL",
        recorded_at="2026-02-13T08:00:00Z",
    )
    weight = make_reading(
        store,
        condition["id"],
        metric="weight",
        value_milli=8200,
        unit="kg",
        recorded_at="2026-02-13T09:00:00Z",
    )
    assert other_unit["in_target"] is None and weight["in_target"] is None
    assert [r["id"] for r in list_readings(store, condition_id=1, metric="weight")] == [
        weight["id"]
    ]
    assert len(list_readings(store, condition_id=1)) == 5
    for overrides in (
        {"unit": "kg"},
        {"metric": "cholesterol"},
        {"value_milli": 0},
        {"value_milli": True},
        {"value_milli": 2_000_001},
        {"metric": "pain_score", "unit": "score", "value_milli": 10_001},
        {"source": "guess"},
        {"recorded_at": "2999-01-01T08:00:00Z"},
        {"recorded_at": "2026-01-01T08:00:00Z"},  # before diagnosis
        {"recorded_at": "2026-02-10 08:00"},  # naive instant refused
        {"lab_order_id": 1},  # lab link needs source lab
    ):
        with pytest.raises(ValidationError):
            make_reading(store, condition["id"], **overrides)
    # Zero is a true value for seizure counts and pain scores.
    seizures = make_reading(
        store, condition["id"], metric="seizure_count", value_milli=0, unit="count"
    )
    assert seizures["value_milli"] == 0
    order = order_lab_test(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        test_name="fructosamine",
        sample_type="serum",
        ordered_by=clinic["veterinarian_id"],
        ordered_at="2026-02-14T08:00:00Z",
    )
    lab_reading = make_reading(
        store,
        condition["id"],
        metric="fructosamine",
        value_milli=350000,
        unit="umol/L",
        source="lab",
        lab_order_id=order["id"],
        recorded_at="2026-02-14T12:00:00Z",
    )
    assert lab_reading["lab_order_id"] == order["id"]
    other = create_second_animal(store, clinic)
    foreign = order_lab_test(
        store,
        actor=ACTOR,
        animal_id=int(other["id"]),  # type: ignore[arg-type]
        test_name="fructosamine",
        sample_type="serum",
        ordered_by=clinic["veterinarian_id"],
    )
    with pytest.raises(ValidationError, match="different animal"):
        make_reading(store, condition["id"], source="lab", lab_order_id=foreign["id"])
    with pytest.raises(NotFoundError, match="lab order 999"):
        make_reading(store, condition["id"], source="lab", lab_order_id=999)


def test_status_transitions_review_and_due(store: Store, clinic: dict[str, int]) -> None:
    condition = make_condition(store, clinic)
    due = conditions_review_due(store, as_of="2026-03-05")
    assert [(row["id"], row["days_overdue"]) for row in due] == [(1, 2)]
    assert conditions_review_due(store, as_of="2026-03-03")[0]["days_overdue"] == 0
    assert conditions_review_due(store, as_of="2026-03-02") == []
    reviewed = review_condition(store, actor=ACTOR, condition_id=1, reviewed_on="2026-03-05")
    assert reviewed["next_review_on"] == "2026-04-04"
    with pytest.raises(ValidationError, match="before the diagnosis"):
        review_condition(store, actor=ACTOR, condition_id=1, reviewed_on="2026-01-01")

    def move(new_status: str, **kw: Any) -> dict[str, Any]:
        return dict(
            change_condition_status(store, actor=ACTOR, condition_id=1, new_status=new_status, **kw)
        )

    assert move("remission", on="2026-03-10", reason="curve stable")["status"] == "remission"
    # Relapse: remission returns to active.
    assert move("active", on="2026-03-20")["status"] == "active"
    with pytest.raises(InvalidStateError, match="cannot become active"):
        move("active")
    with pytest.raises(ValidationError, match="needs a reason and a date"):
        move("resolved")
    with pytest.raises(ValidationError, match="needs a reason and a date"):
        move("resolved", reason="remission sustained")
    with pytest.raises(ValidationError, match="before the diagnosis"):
        move("resolved", reason="x", on="2026-01-01")
    resolved = move("resolved", reason="remission sustained", on="2026-04-01")
    assert resolved["status_reason"] == "remission sustained"
    assert resolved["status_on"] == "2026-04-01"
    with pytest.raises(InvalidStateError, match="final"):
        move("active", on="2026-04-02")
    # Resolved: out of review-due, record closed to new children.
    assert conditions_review_due(store, as_of="2026-12-01") == []
    with pytest.raises(InvalidStateError, match="resolved"):
        make_reading(store, 1)
    with pytest.raises(InvalidStateError, match="resolved"):
        make_schedule(store, clinic, 1)
    with pytest.raises(InvalidStateError, match="resolved"):
        review_condition(store, actor=ACTOR, condition_id=1, reviewed_on="2026-04-02")
    # A recurrence after resolution is a new row, not a reopening.
    recurrence = make_condition(store, clinic, diagnosed_on="2026-05-01")
    assert recurrence["id"] != condition["id"] and recurrence["status"] == "active"


def test_schedule_overlap_and_lifecycle(store: Store, clinic: dict[str, int]) -> None:
    condition = make_condition(store, clinic)
    medicine = create_medicine(store, actor=ACTOR, sku="INS-1", name="Insulin", unit="vial")
    schedule = make_schedule(store, clinic, 1, medicine_id=medicine["id"])
    assert schedule["status"] == "active" and schedule["prescribed_by_name"] == "Grace Hopper"
    # Same drug, overlapping window (case-insensitive) refuses.
    with pytest.raises(ValidationError, match="already covers insulin"):
        make_schedule(store, clinic, 1, drug_name="Insulin", starts_on="2026-02-15")
    # Paused still blocks; a different drug does not.
    paused = change_schedule_status(store, actor=ACTOR, schedule_id=1, new_status="paused")
    assert paused["status"] == "paused"
    with pytest.raises(ValidationError, match="already covers"):
        make_schedule(store, clinic, 1, starts_on="2026-02-15")
    make_schedule(store, clinic, 1, drug_name="benazepril", dose_text="5mg", frequency_per_day=1)
    resumed = change_schedule_status(store, actor=ACTOR, schedule_id=1, new_status="active")
    assert resumed["status"] == "active"
    with pytest.raises(InvalidStateError, match="cannot become active"):
        change_schedule_status(store, actor=ACTOR, schedule_id=1, new_status="active")
    stopped = change_schedule_status(
        store, actor=ACTOR, schedule_id=1, new_status="stopped", on="2026-03-01"
    )
    assert stopped["ends_on"] == "2026-03-01"
    with pytest.raises(InvalidStateError, match="final"):
        change_schedule_status(store, actor=ACTOR, schedule_id=1, new_status="paused")
    # After stopping, the same drug can be scheduled again (dose change).
    replacement = make_schedule(store, clinic, 1, dose_text="3 units", starts_on="2026-03-02")
    assert replacement["dose_text"] == "3 units"
    assert [s["id"] for s in list_schedules(store, condition_id=1, status="active")] == [2, 3]
    for overrides in (
        {"frequency_per_day": 0},
        {"frequency_per_day": 7},
        {"starts_on": "2026-03-10", "ends_on": "2026-03-01"},
        {"drug_name": " "},
        {"prescribed_by": clinic["nurse_id"]},
    ):
        with pytest.raises(ValidationError):
            make_schedule(store, clinic, 1, **overrides)
    with pytest.raises(NotFoundError, match="medicine 999"):
        make_schedule(store, clinic, 1, drug_name="x", medicine_id=999)
    with pytest.raises(ValidationError, match="stop date"):
        change_schedule_status(
            store, actor=ACTOR, schedule_id=2, new_status="stopped", on="2026-01-01"
        )
    with pytest.raises(NotFoundError, match="medication schedule 999"):
        get_schedule(store, 999)
    assert condition["id"] == 1


def test_adherence_percent_streak_and_window(store: Store, clinic: dict[str, int]) -> None:
    make_condition(store, clinic)
    schedule = make_schedule(store, clinic, 1, ends_on="2026-02-28")
    days = [
        ("2026-02-01", True),
        ("2026-02-02", True),
        ("2026-02-03", False),
        ("2026-02-04", True),
        ("2026-02-05", False),
        ("2026-02-06", False),
        ("2026-02-07", False),
    ]
    for due_on, taken in days:
        log_day(store, schedule["id"], due_on, taken)
    report = adherence_report(store, schedule_id=1, from_on="2026-02-01", to_on="2026-02-28")
    assert report["logged_days"] == 7 and report["taken_days"] == 3
    assert report["missed_days"] == 4 and report["adherence_percent"] == 42.86
    assert report["missed_streak"] == 3
    # A narrower window recomputes over its own logs.
    early = adherence_report(store, schedule_id=1, from_on="2026-02-01", to_on="2026-02-04")
    assert early["adherence_percent"] == 75.0 and early["missed_streak"] == 0
    empty = adherence_report(store, schedule_id=1, from_on="2026-02-10", to_on="2026-02-20")
    assert empty["logged_days"] == 0 and empty["adherence_percent"] is None
    assert empty["missed_streak"] == 0
    with pytest.raises(ConflictError, match="already has an adherence log"):
        log_day(store, 1, "2026-02-01", False)
    for due_on in ("2026-01-31", "2026-03-01", "2999-01-01"):
        with pytest.raises(ValidationError):
            log_day(store, 1, due_on, True)
    with pytest.raises(ValidationError, match="taken must be"):
        log_adherence(
            store,
            actor=ACTOR,
            schedule_id=1,
            due_on="2026-02-08",
            taken=1,
            recorded_by="owner",  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError, match="to on"):
        adherence_report(store, schedule_id=1, from_on="2026-02-10", to_on="2026-02-01")
    # Backfill inside the window still works after stopping.
    change_schedule_status(store, actor=ACTOR, schedule_id=1, new_status="stopped", on="2026-02-20")
    assert log_day(store, 1, "2026-02-08", True)["taken"] is True
    with pytest.raises(ValidationError, match="outside schedule"):
        log_day(store, 1, "2026-02-21", True)


def test_flare_episodes(store: Store, clinic: dict[str, int]) -> None:
    make_condition(
        store,
        clinic,
        condition_code="epilepsy",
        **{
            "target_metric": None,
            "target_unit": None,
            "target_low_milli": None,
            "target_high_milli": None,
        },
    )

    def flare(**kw: Any) -> dict[str, Any]:
        values: dict[str, Any] = {
            "actor": ACTOR,
            "condition_id": 1,
            "started_on": "2026-02-10",
            "severity": "moderate",
            "signs": "cluster seizures",
            "recorded_by": "owner",
            **kw,
        }
        return dict(start_flare(store, **values))

    episode = flare()
    assert episode["ended_on"] is None
    with pytest.raises(InvalidStateError, match="still open"):
        flare(started_on="2026-02-11")
    with pytest.raises(ValidationError, match="before the flare started"):
        end_flare(store, actor=ACTOR, flare_id=1, ended_on="2026-02-09")
    ended = end_flare(
        store,
        actor=ACTOR,
        flare_id=1,
        ended_on="2026-02-12",
        treatment_notes="rescue protocol",
    )
    assert ended["treatment_notes"] == "rescue protocol"
    with pytest.raises(InvalidStateError, match="already ended"):
        end_flare(store, actor=ACTOR, flare_id=1, ended_on="2026-02-13")
    flare(started_on="2026-03-01", severity="mild", signs="single seizure")
    assert [f["id"] for f in list_flares(store, condition_id=1)] == [2, 1]
    for overrides in (
        {"severity": "awful"},
        {"signs": " "},
        {"started_on": "2026-01-01"},
        {"started_on": "2999-01-01"},
    ):
        with pytest.raises((ValidationError, InvalidStateError)):
            flare(**overrides)


def test_summary_detail_keys_export_and_health(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    condition = make_condition(store, clinic)
    make_reading(store, 1, value_milli=8000, recorded_at="2026-02-10T08:00:00Z")
    make_reading(store, 1, value_milli=15000, recorded_at="2026-02-11T08:00:00Z")
    make_reading(store, 1, value_milli=9000, recorded_at="2026-02-12T08:00:00Z")
    make_reading(
        store, 1, metric="weight", value_milli=8200, unit="kg", recorded_at="2026-02-12T09:00:00Z"
    )
    schedule = make_schedule(store, clinic, 1)
    for due_on, taken in (
        ("2026-02-10", True),
        ("2026-02-11", True),
        ("2026-02-12", False),
        ("2026-02-13", True),
    ):
        log_day(store, schedule["id"], due_on, taken)
    start_flare(
        store,
        actor=ACTOR,
        condition_id=1,
        started_on="2026-02-12",
        severity="mild",
        signs="lethargy",
        recorded_by="owner",
    )
    summary = chronic_summary(store, animal_id=clinic["animal_id"], as_of="2026-03-05")
    assert summary["animal_name"] == "Biscuit" and summary["as_of"] == "2026-03-05"
    entry = summary["conditions"][0]
    assert entry["readings"] == 4 and entry["in_target_percent"] == 66.67
    assert entry["adherence_percent"] == 75.0 and entry["open_flares"] == 1
    assert entry["review_overdue_days"] == 2
    latest = {r["metric"]: r["value_milli"] for r in entry["latest_readings"]}
    assert latest == {"glucose": 9000, "weight": 8200}
    detail = condition_detail(store, 1)
    assert detail["condition"]["id"] == 1 and len(detail["schedules"]) == 1
    assert len(detail["flares"]) == 1 and len(detail["latest_readings"]) == 2
    other = create_second_animal(store, clinic)
    empty = chronic_summary(store, animal_id=int(other["id"]))  # type: ignore[arg-type]
    assert empty["conditions"] == []
    with pytest.raises(NotFoundError, match="animal 999"):
        chronic_summary(store, animal_id=999)

    reading = list_readings(store, condition_id=1)[0]
    log = log_day(store, 1, "2026-02-14", True)
    report = adherence_report(store, schedule_id=1, from_on="2026-02-01", to_on="2026-02-28")
    due = conditions_review_due(store, as_of="2026-03-05")[0]
    assert set(condition) == set(ChronicCondition.__annotations__)
    assert set(reading) == set(MonitoringReading.__annotations__)
    assert set(schedule) == set(MedicationSchedule.__annotations__)
    assert set(log) == set(AdherenceLog.__annotations__)
    assert set(report) == set(AdherenceReport.__annotations__)
    assert set(detail["flares"][0]) == set(FlareEpisode.__annotations__)
    assert set(detail) == set(ChronicConditionDetail.__annotations__)
    assert set(entry) == set(ConditionSummary.__annotations__)
    assert set(summary) == set(ChronicSummary.__annotations__)
    assert set(due) == set(ReviewDueCondition.__annotations__)
    # Export-only: each entity exports its rows, import refuses.
    for entity, rows in (
        ("chronic_conditions", 1),
        ("monitoring_readings", 4),
        ("medication_schedules", 1),
        ("adherence_logs", 5),
        ("flare_episodes", 1),
    ):
        out = tmp_path / f"{entity}.json"
        result = export_entity(store, entity=entity, export_format="json", out_path=str(out))
        assert result["rows"] == rows
        with pytest.raises(ValidationError, match="not importable"):
            import_entity(store, actor=ACTOR, entity=entity, import_format="json", in_path=str(out))
    counts = health_report(store)["counts"]
    assert counts["chronic_conditions"] == 1 and counts["monitoring_readings"] == 4
    assert counts["medication_schedules"] == 1 and counts["adherence_logs"] == 5
    assert counts["flare_episodes"] == 1
    audited = {
        row[0]
        for row in store.connection.execute(
            "SELECT entity FROM audit_log WHERE entity IN"
            " ('chronic_condition', 'monitoring_reading',"
            "  'medication_schedule', 'adherence_log', 'flare_episode')"
        )
    }
    assert audited == {
        "chronic_condition",
        "monitoring_reading",
        "medication_schedule",
        "adherence_log",
        "flare_episode",
    }


def test_chronic_cli_json_and_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    seed_cli_clinic(db)

    def run(*argv: str) -> Any:
        return ok_json_as(db, ACTOR, capsys, *argv)

    condition = run(
        "chronic-condition",
        "add",
        "--animal-id",
        "1",
        "--condition-code",
        "diabetes",
        "--diagnosed-on",
        "2026-02-01",
        "--diagnosed-by",
        "1",
        "--target-metric",
        "glucose",
        "--target-unit",
        "mmol/L",
        "--target-low-milli",
        "4500",
        "--target-high-milli",
        "12000",
        "--review-interval-days",
        "30",
    )
    assert condition["next_review_on"] == "2026-03-03"
    reading = run(
        "monitoring",
        "record",
        "--condition-id",
        "1",
        "--metric",
        "glucose",
        "--value-milli",
        "8000",
        "--unit",
        "mmol/L",
        "--recorded-by",
        "owner",
        "--source",
        "home",
        "--recorded-at",
        "2026-02-10T08:00:00Z",
    )
    assert reading["in_target"] is True
    run(
        "medication-schedule",
        "add",
        "--condition-id",
        "1",
        "--drug-name",
        "insulin",
        "--dose-text",
        "2 units",
        "--frequency-per-day",
        "2",
        "--starts-on",
        "2026-02-01",
        "--prescribed-by",
        "1",
    )
    run(
        "adherence",
        "log",
        "--schedule-id",
        "1",
        "--due-on",
        "2026-02-10",
        "--taken",
        "--recorded-by",
        "owner",
    )
    run(
        "adherence",
        "log",
        "--schedule-id",
        "1",
        "--due-on",
        "2026-02-11",
        "--missed",
        "--recorded-by",
        "owner",
    )
    report = run(
        "adherence",
        "report",
        "--schedule-id",
        "1",
        "--from-on",
        "2026-02-01",
        "--to-on",
        "2026-02-28",
    )
    assert report["adherence_percent"] == 50.0 and report["missed_streak"] == 1
    run(
        "flare",
        "start",
        "--condition-id",
        "1",
        "--started-on",
        "2026-02-12",
        "--severity",
        "mild",
        "--signs",
        "lethargy",
        "--recorded-by",
        "owner",
    )
    ended = run("flare", "end", "1", "--ended-on", "2026-02-13")
    assert ended["ended_on"] == "2026-02-13"
    assert run("flare", "list", "--condition-id", "1")
    assert run("monitoring", "list", "--condition-id", "1")
    assert run("medication-schedule", "list", "--condition-id", "1")
    assert run("medication-schedule", "pause", "1")["status"] == "paused"
    assert run("medication-schedule", "resume", "1")["status"] == "active"
    detail = run("chronic-condition", "show", "1")
    assert detail["latest_readings"][0]["value_milli"] == 8000
    assert run("chronic-condition", "list", "--animal-id", "1")
    due = run("chronic-condition", "review-due", "--as-of", "2026-03-05")
    assert due[0]["days_overdue"] == 2
    reviewed = run("chronic-condition", "review", "1", "--reviewed-on", "2026-03-05")
    assert reviewed["next_review_on"] == "2026-04-04"
    summary = run("chronic-condition", "summary", "--animal-id", "1", "--as-of", "2026-03-05")
    assert summary["conditions"][0]["in_target_percent"] == 100.0
    assert (
        run("chronic-condition", "status", "1", "--status", "remission", "--on", "2026-03-10")[
            "status"
        ]
        == "remission"
    )
    assert run("medication-schedule", "stop", "1", "--on", "2026-03-10")["status"] == "stopped"
    code, err = err_cli_as(
        db,
        ACTOR,
        capsys,
        "monitoring",
        "record",
        "--condition-id",
        "1",
        "--metric",
        "glucose",
        "--value-milli",
        "8000",
        "--unit",
        "kg",
        "--recorded-by",
        "owner",
    )
    assert code == 2 and "unit for glucose" in err
    code, err = err_cli_as(db, ACTOR, capsys, "chronic-condition", "show", "99")
    assert code == 1 and "does not exist" in err


def test_migration_28_upgrades_a_schema_27_database(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    connection = database_at_schema(path, 27)
    connection.execute(
        "INSERT INTO owners (id, full_name, email, created_at)"
        " VALUES (1, 'Ada', 'ada@example.com', '2026-01-01T00:00:00Z')"
    )
    connection.commit()
    connection.close()
    with Store(path) as upgraded:
        assert upgraded.schema_version == 28
        tables = {
            row[0]
            for row in upgraded.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
                " AND (name LIKE 'chronic%' OR name LIKE 'monitoring%'"
                " OR name LIKE 'medication%' OR name LIKE 'adherence%'"
                " OR name LIKE 'flare%')"
            )
        }
        assert tables == {
            "chronic_conditions",
            "monitoring_readings",
            "medication_schedules",
            "adherence_logs",
            "flare_episodes",
        }
        owner = upgraded.connection.execute("SELECT full_name FROM owners WHERE id = 1").fetchone()
        assert owner[0] == "Ada"
        assert health_report(upgraded)["counts"]["chronic_conditions"] == 0
