"""Emergency triage and critical-care monitoring: domain, reporting, CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from tests.conftest import (
    ACTOR,
    assert_export_only,
    create_second_animal,
    database_at_schema,
    err_cli_as,
    ok_json_as,
    quality_findings,
    raw_sql,
    seed_cli_clinic,
    seed_legacy_owner,
    table_names,
)

from vetora import (
    critical_care,
    critical_care_observations,
    critical_care_reporting,
    triage,
    triage_lifecycle,
    triage_reporting,
)
from vetora.branches import create_branch, deactivate_branch
from vetora.death import list_death_records, record_death
from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from vetora.health import health_report
from vetora.hospital import admit_animal, create_ward_cage
from vetora.hospital_lifecycle import discharge_admission
from vetora.registry import create_staff, get_animal
from vetora.results_triage import (
    BranchMonitoringSummary,
    MonitoringChart,
    MonitoringObservation,
    MonitoringTrend,
    OverdueMonitoringChart,
    OverdueTriageAssessment,
    TriageAssessment,
    TriageCategorySummary,
)
from vetora.store import Store

ASSESSED = "2026-01-05T09:00:00Z"


def assess(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "assessed_by": clinic["nurse_id"],
        "presenting_complaint": "collapsed at home",
        "category": 2,
        "assessed_at": ASSESSED,
        "heart_rate": 170,
        "respiratory_rate": 36,
        "temperature_c": "39.6",
        "mucous_membrane": "pale",
        "crt_seconds": "2.5",
        "pain_score": 6,
        "mentation": "dull",
    }
    values.update(overrides)
    return dict(triage.assess_triage(store, **values))


def admit(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    cage = create_ward_cage(
        store,
        actor=ACTOR,
        name=f"Ward {overrides.pop('cage_suffix', '1')}",
        kind="standard",
        capacity=2,
    )
    values: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "cage_id": cage["id"],
        "attending_vet_id": clinic["veterinarian_id"],
        "reason": "collapsed",
        "admitted_at": "2026-01-05T09:30:00Z",
    }
    values.update(overrides)
    return dict(admit_animal(store, **values))


def start_chart(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "started_by": clinic["nurse_id"],
        "interval_minutes": 30,
        "started_at": "2026-01-05T09:30:00Z",
    }
    values.update(overrides)
    return dict(critical_care.start_chart(store, **values))


def observe(
    store: Store, clinic: dict[str, int], chart_id: int, **overrides: Any
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "chart_id": chart_id,
        "observer_id": clinic["nurse_id"],
        "observed_at": "2026-01-05T09:30:00Z",
        "heart_rate": 120,
        "pain_score": 3,
    }
    values.update(overrides)
    return dict(critical_care_observations.record_observation(store, **values))


def test_assessment_shape_disposition_and_overdue(store: Store, clinic: dict[str, int]) -> None:
    row = assess(store, clinic)
    assert set(row) == set(TriageAssessment.__annotations__)
    assert row["category_colour"] == "orange" and row["reassessment_target_minutes"] == 30
    assert row["temperature_c"] == "39.6" and row["crt_seconds"] == "2.5"
    assert row["disposition"] is None and row["red_flags"] == [] and row["red_flag"] is False
    assert row["branch_code"] == "MAIN" and row["assessed_by_name"] == "Alan Turing"
    # Not overdue inside the target, overdue after it, minutes exact.
    assert triage_reporting.reassessment_overdue(store, as_of="2026-01-05T09:30:00Z") == []
    overdue = triage_reporting.reassessment_overdue(store, as_of="2026-01-05T10:00:00Z")
    assert set(overdue[0]) == set(OverdueTriageAssessment.__annotations__)
    assert overdue[0]["reassessment_due_at"] == "2026-01-05T09:30:00Z"
    assert overdue[0]["minutes_overdue"] == 30
    assert triage_reporting.reassessment_overdue(store, as_of="2026-01-05T10:00:00Z", branch="MAIN")
    with pytest.raises(ValidationError, match="limit must be positive"):
        triage_reporting.reassessment_overdue(store, limit=0)
    findings = quality_findings(store, "triage_reassessment_overdue", as_of="2026-01-05T10:00:00Z")
    assert [f["entity_id"] for f in findings] == [row["id"]]
    admission = admit(store, clinic)
    decided = triage_lifecycle.set_disposition(
        store,
        actor=ACTOR,
        assessment_id=row["id"],
        disposition="admit",
        disposition_at="2026-01-05T09:20:00Z",
        admission_id=admission["id"],
    )
    assert decided["disposition"] == "admit" and decided["admission_id"] == admission["id"]
    assert triage_reporting.reassessment_overdue(store, as_of="2026-01-05T10:00:00Z") == []
    with pytest.raises(InvalidStateError, match="already has disposition"):
        triage_lifecycle.set_disposition(
            store, actor=ACTOR, assessment_id=row["id"], disposition="refer"
        )
    summary = triage_reporting.category_summary(store)
    assert [set(r) == set(TriageCategorySummary.__annotations__) for r in summary] == [True] * 5
    assert summary[1]["assessments"] == 1 and summary[1]["admitted"] == 1
    assert summary[1]["avg_disposition_minutes"] == 20.0 and summary[0]["assessments"] == 0
    assert (
        triage_reporting.category_summary(store, from_date="2026-02-01", to_date="2026-02-28")[1][
            "assessments"
        ]
        == 0
    )


def test_red_flag_warnings_are_derived_not_refused(store: Store, clinic: dict[str, int]) -> None:
    low = assess(
        store,
        clinic,
        category=5,
        heart_rate=190,
        pain_score=9,
        mucous_membrane="cyanotic",
        crt_seconds="3.0",
        mentation="comatose",
    )
    assert low["red_flag"] is True
    assert low["red_flags"] == [
        "vitals_suggest_higher_acuity",
        "severe_pain_low_acuity",
        "abnormal_mentation_low_acuity",
        "poor_perfusion_low_acuity",
    ]
    bare = assess(
        store,
        clinic,
        category=1,
        heart_rate=None,
        respiratory_rate=None,
        temperature_c=None,
        mucous_membrane=None,
        crt_seconds=None,
        pain_score=None,
        mentation=None,
    )
    assert bare["red_flags"] == ["high_acuity_without_vitals"]
    cold = assess(
        store,
        clinic,
        category=4,
        heart_rate=90,
        respiratory_rate=16,
        temperature_c="36.0",
        mucous_membrane="pink",
        crt_seconds="1.0",
        pain_score=1,
        mentation="bright",
    )
    assert cold["red_flags"] == ["vitals_suggest_higher_acuity"]
    listed = triage_lifecycle.list_assessments(store, pending_only=True)
    assert [r["category"] for r in listed] == [1, 4, 5]
    assert triage_lifecycle.list_assessments(store, category=5)[0]["id"] == low["id"]
    assert triage_lifecycle.list_assessments(store, animal_id=clinic["animal_id"], branch="MAIN")
    assert triage_lifecycle.list_assessments(store, disposition="refer") == []


def test_assessment_validation(store: Store, clinic: dict[str, int]) -> None:
    bad: list[dict[str, Any]] = [
        {"category": 0},
        {"category": 6},
        {"category": True},
        {"disposition": "send_home"},
        {"mucous_membrane": "green"},
        {"mentation": "sleepy"},
        {"heart_rate": 9},
        {"heart_rate": 301},
        {"respiratory_rate": 121},
        {"pain_score": 11},
        {"temperature_c": "45.1"},
        {"crt_seconds": "0"},
        {"crt_seconds": "10.5"},
        {"crt_seconds": "1.25"},
        {"presenting_complaint": "  "},
        {"cause": "unknown"},
        {"admission_id": 1},
        {"assessed_at": "2999-01-01T00:00:00Z"},
        {"disposition": "dead_on_arrival"},
        {"disposition": "dead_on_arrival", "category": 1},
        {"assessed_by": 999},
        {"animal_id": 999},
        {"branch": "NOWHERE"},
    ]
    for overrides in bad:
        with pytest.raises((ValidationError, NotFoundError)):
            assess(store, clinic, **overrides)
    inactive = create_staff(
        store,
        actor=ACTOR,
        full_name="Former Nurse",
        role="nurse",
        email="former@example.com",
        active=False,
    )
    with pytest.raises((ValidationError, InvalidStateError)):
        assess(store, clinic, assessed_by=inactive["id"])
    with pytest.raises(NotFoundError, match="triage assessment 999"):
        triage.get_assessment(store, 999)
    with pytest.raises(ValidationError, match="category"):
        triage_lifecycle.list_assessments(store, category=9)


def test_dead_on_arrival_creates_and_links_death_record(
    store: Store, clinic: dict[str, int]
) -> None:
    row = assess(
        store,
        clinic,
        category=1,
        disposition="dead_on_arrival",
        heart_rate=None,
        respiratory_rate=None,
        temperature_c=None,
        mucous_membrane=None,
        crt_seconds=None,
        pain_score=None,
        mentation=None,
        cause="road traffic collision",
    )
    assert row["death_record_id"] == 1 and row["red_flags"] == []
    deaths = list_death_records(store, manner="dead_on_arrival")
    assert deaths[0]["cause"] == "road traffic collision"
    assert get_animal(store, clinic["animal_id"])["deceased"] is True
    # Any further triage for the deceased animal refuses, including a
    # second dead-on-arrival record for the same death.
    with pytest.raises(InvalidStateError, match="no new triage"):
        assess(store, clinic)
    with pytest.raises(InvalidStateError, match="already has triage assessment"):
        assess(
            store,
            clinic,
            category=1,
            disposition="dead_on_arrival",
            heart_rate=None,
            respiratory_rate=None,
            temperature_c=None,
            mucous_membrane=None,
            crt_seconds=None,
            pain_score=None,
            mentation=None,
        )


def test_dead_on_arrival_links_existing_and_refuses_relabel(
    store: Store, clinic: dict[str, int]
) -> None:
    second = create_second_animal(store, clinic)
    record_death(
        store,
        actor=ACTOR,
        animal_id=int(second["id"]),
        manner="dead_on_arrival",
        died_at="2026-01-04T08:00:00Z",
        recorded_by=clinic["veterinarian_id"],
    )
    linked = assess(
        store,
        clinic,
        animal_id=int(second["id"]),
        category=1,
        disposition="dead_on_arrival",
        heart_rate=None,
        respiratory_rate=None,
        temperature_c=None,
        mucous_membrane=None,
        crt_seconds=None,
        pain_score=None,
        mentation=None,
    )
    assert linked["death_record_id"] == 1
    record_death(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        manner="natural",
        died_at="2026-01-04T08:00:00Z",
        recorded_by=clinic["veterinarian_id"],
    )
    with pytest.raises(InvalidStateError, match="cannot relabel"):
        assess(
            store,
            clinic,
            category=1,
            disposition="dead_on_arrival",
            heart_rate=None,
            respiratory_rate=None,
            temperature_c=None,
            mucous_membrane=None,
            crt_seconds=None,
            pain_score=None,
            mentation=None,
        )


def test_disposition_rules(store: Store, clinic: dict[str, int]) -> None:
    row = assess(store, clinic)
    with pytest.raises(ValidationError, match="disposition"):
        triage_lifecycle.set_disposition(
            store, actor=ACTOR, assessment_id=row["id"], disposition="dead_on_arrival"
        )
    with pytest.raises(ValidationError, match="only an admit"):
        triage_lifecycle.set_disposition(
            store, actor=ACTOR, assessment_id=row["id"], disposition="refer", admission_id=1
        )
    with pytest.raises(ValidationError, match="future"):
        triage_lifecycle.set_disposition(
            store,
            actor=ACTOR,
            assessment_id=row["id"],
            disposition="refer",
            disposition_at="2999-01-01T00:00:00Z",
        )
    with pytest.raises(ValidationError, match="before the assessment"):
        triage_lifecycle.set_disposition(
            store,
            actor=ACTOR,
            assessment_id=row["id"],
            disposition="refer",
            disposition_at="2026-01-05T08:00:00Z",
        )
    record_death(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        manner="natural",
        died_at="2026-01-05T10:00:00Z",
        recorded_by=clinic["veterinarian_id"],
    )
    with pytest.raises(InvalidStateError, match="deceased"):
        triage_lifecycle.set_disposition(
            store,
            actor=ACTOR,
            assessment_id=row["id"],
            disposition="refer",
            disposition_at="2026-01-05T10:30:00Z",
        )


def test_admission_link_rules(store: Store, clinic: dict[str, int]) -> None:
    admission = admit(store, clinic)
    with pytest.raises(NotFoundError, match="admission 999"):
        assess(store, clinic, disposition="admit", admission_id=999)
    second = create_second_animal(store, clinic)
    with pytest.raises(ValidationError, match="different animal"):
        assess(
            store,
            clinic,
            animal_id=int(second["id"]),
            disposition="admit",
            admission_id=admission["id"],
        )
    with pytest.raises(ValidationError, match="must not predate"):
        assess(
            store,
            clinic,
            assessed_at="2026-01-05T10:00:00Z",
            disposition="admit",
            admission_id=admission["id"],
        )
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    with pytest.raises(ValidationError, match="different branch"):
        assess(store, clinic, branch="NORTH", disposition="admit", admission_id=admission["id"])
    discharge_admission(
        store,
        actor=ACTOR,
        admission_id=admission["id"],
        summary="Recovered",
        discharged_by=clinic["veterinarian_id"],
        at="2026-01-06T09:00:00Z",
    )
    with pytest.raises(InvalidStateError, match="no longer in the ward|still in the ward"):
        assess(store, clinic, disposition="admit", admission_id=admission["id"])


def test_chart_lifecycle_observations_and_trend(store: Store, clinic: dict[str, int]) -> None:
    admission = admit(store, clinic)
    chart = start_chart(store, clinic, animal_id=None, admission_id=admission["id"])
    assert set(chart) == set(MonitoringChart.__annotations__)
    assert chart["animal_id"] == clinic["animal_id"] and chart["status"] == "active"
    assert chart["observation_count"] == 0 and chart["next_due_at"] == "2026-01-05T10:00:00Z"
    with pytest.raises(ConflictError, match="already has an active monitoring chart"):
        start_chart(store, clinic, animal_id=None, admission_id=admission["id"])
    first = observe(
        store,
        clinic,
        chart["id"],
        temperature_c="38.5",
        spo2_percent=98,
        systolic_bp=110,
        diastolic_bp=70,
        respiratory_rate=20,
        mentation="quiet",
    )
    assert set(first) == set(MonitoringObservation.__annotations__)
    assert first["temperature_c"] == "38.5" and first["observer_name"] == "Alan Turing"
    observe(
        store,
        clinic,
        chart["id"],
        observed_at="2026-01-05T10:00:00Z",
        heart_rate=165,
        pain_score=7,
        temperature_c="39.1",
    )
    detail = critical_care_reporting.chart_detail(store, chart_id=chart["id"])
    assert set(detail["trend"]) == set(MonitoringTrend.__annotations__)
    trend = detail["trend"]
    assert trend["observations"] == 2 and trend["latest_observed_at"] == "2026-01-05T10:00:00Z"
    assert trend["heart_rate"] == {
        "first": 120,
        "latest": 165,
        "min": 120,
        "max": 165,
        "avg": 142.5,
        "count": 2,
    }
    assert trend["temperature_c"]["avg"] == 38.8 and trend["spo2_percent"]["count"] == 1
    assert trend["deterioration"] is True
    assert trend["deterioration_reasons"] == [
        "pain_score rose 3 -> 7",
        "heart_rate rose 120 -> 165",
    ]
    assert len(detail["observations"]) == 2
    overdue = critical_care_reporting.observations_overdue(store, as_of="2026-01-05T11:00:00Z")
    assert set(overdue[0]) == set(OverdueMonitoringChart.__annotations__)
    assert (
        overdue[0]["minutes_overdue"] == 30 and overdue[0]["next_due_at"] == "2026-01-05T10:30:00Z"
    )
    findings = quality_findings(
        store, "monitoring_observation_overdue", as_of="2026-01-05T11:00:00Z"
    )
    assert [f["entity_id"] for f in findings] == [chart["id"]]
    summary = critical_care_reporting.branch_summary(store, as_of="2026-01-05T11:00:00Z")
    assert set(summary[0]) == set(BranchMonitoringSummary.__annotations__)
    assert summary[0]["active"] == 1 and summary[0]["observations"] == 2
    assert summary[0]["overdue"] == 1
    closed = critical_care.close_chart(
        store,
        actor=ACTOR,
        chart_id=chart["id"],
        closed_by=clinic["nurse_id"],
        reason="stable, stepping down",
        closed_at="2026-01-05T11:00:00Z",
    )
    assert closed["status"] == "closed" and closed["next_due_at"] is None
    assert critical_care_reporting.observations_overdue(store, as_of="2026-01-05T12:00:00Z") == []
    with pytest.raises(InvalidStateError, match="already closed"):
        critical_care.close_chart(
            store,
            actor=ACTOR,
            chart_id=chart["id"],
            closed_by=clinic["nurse_id"],
            reason="again",
        )
    with pytest.raises(InvalidStateError, match="only while a chart is active"):
        observe(store, clinic, chart["id"], observed_at="2026-01-05T11:30:00Z")
    # A fresh chart may start on the admission once the old one closed.
    again = start_chart(
        store,
        clinic,
        animal_id=None,
        admission_id=admission["id"],
        started_at="2026-01-05T11:30:00Z",
    )
    assert again["id"] != chart["id"]
    empty = critical_care_reporting.chart_trend(store, chart_id=again["id"])
    assert empty["observations"] == 0 and empty["deterioration"] is False
    assert empty["heart_rate"]["first"] is None and empty["latest_observed_at"] is None
    assert [c["id"] for c in critical_care.list_charts(store, status="active")] == [again["id"]]
    assert critical_care.list_charts(
        store, animal_id=clinic["animal_id"], admission_id=admission["id"], branch="MAIN"
    )


def test_chart_and_observation_validation(store: Store, clinic: dict[str, int]) -> None:
    with pytest.raises(ValidationError, match="needs an animal or an admission"):
        start_chart(store, clinic, animal_id=None)
    for overrides in (
        {"interval_minutes": 4},
        {"interval_minutes": 1441},
        {"started_at": "2999-01-01T00:00:00Z"},
        {"admission_id": 999},
        {"branch": "NOWHERE"},
        {"started_by": 999},
        {"animal_id": 999},
    ):
        with pytest.raises((ValidationError, NotFoundError)):
            start_chart(store, clinic, **overrides)
    admission = admit(store, clinic)
    second = create_second_animal(store, clinic)
    with pytest.raises(ValidationError, match="different animal"):
        start_chart(store, clinic, animal_id=int(second["id"]), admission_id=admission["id"])
    with pytest.raises(ValidationError, match="before admission"):
        start_chart(
            store,
            clinic,
            animal_id=None,
            admission_id=admission["id"],
            started_at="2026-01-05T09:00:00Z",
        )
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    with pytest.raises(ValidationError, match="different branch"):
        start_chart(store, clinic, animal_id=None, admission_id=admission["id"], branch="NORTH")
    chart = start_chart(store, clinic)
    bad: list[dict[str, Any]] = [
        {"heart_rate": None, "pain_score": None},
        {"systolic_bp": 110},
        {"systolic_bp": 70, "diastolic_bp": 70},
        {"spo2_percent": 49},
        {"heart_rate": 301},
        {"mentation": "sleepy"},
        {"observed_at": "2026-01-05T09:00:00Z"},
        {"observed_at": "2999-01-01T00:00:00Z"},
        {"observer_id": 999},
    ]
    for overrides in bad:
        with pytest.raises((ValidationError, NotFoundError)):
            observe(store, clinic, chart["id"], **overrides)
    with pytest.raises(ValidationError, match="close reason"):
        critical_care.close_chart(
            store,
            actor=ACTOR,
            chart_id=chart["id"],
            closed_by=clinic["nurse_id"],
            reason=" ",
        )
    with pytest.raises(ValidationError, match="before the chart started"):
        critical_care.close_chart(
            store,
            actor=ACTOR,
            chart_id=chart["id"],
            closed_by=clinic["nurse_id"],
            reason="early",
            closed_at="2026-01-05T09:00:00Z",
        )
    with pytest.raises(ValidationError, match="future"):
        critical_care.close_chart(
            store,
            actor=ACTOR,
            chart_id=chart["id"],
            closed_by=clinic["nurse_id"],
            reason="later",
            closed_at="2999-01-01T00:00:00Z",
        )
    with pytest.raises(NotFoundError, match="monitoring chart 999"):
        critical_care.get_chart(store, 999)
    with pytest.raises(ValidationError, match="status"):
        critical_care.list_charts(store, status="paused")


def test_chart_admission_closed_and_death_closes_chart(
    store: Store, clinic: dict[str, int]
) -> None:
    admission = admit(store, clinic)
    chart = start_chart(store, clinic, animal_id=None, admission_id=admission["id"])
    discharge_admission(
        store,
        actor=ACTOR,
        admission_id=admission["id"],
        summary="Recovered",
        discharged_by=clinic["veterinarian_id"],
        at="2026-01-06T09:00:00Z",
    )
    with pytest.raises(InvalidStateError, match="close the monitoring chart"):
        observe(store, clinic, chart["id"], observed_at="2026-01-06T10:00:00Z")
    findings = quality_findings(store, "monitoring_chart_admission_closed")
    assert [f["entity_id"] for f in findings] == [chart["id"]]
    with pytest.raises(InvalidStateError, match="no longer in the ward"):
        start_chart(
            store,
            clinic,
            animal_id=None,
            admission_id=admission["id"],
            started_at="2026-01-06T10:00:00Z",
        )
    record_death(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        manner="natural",
        died_at="2026-01-06T12:00:00Z",
        recorded_by=clinic["veterinarian_id"],
    )
    closed = critical_care.get_chart(store, chart["id"])
    assert closed["status"] == "closed" and closed["close_reason"] == "animal deceased"
    assert closed["closed_at"] == "2026-01-06T12:00:00Z"
    with pytest.raises(InvalidStateError, match="deceased"):
        start_chart(store, clinic, started_at="2026-01-06T13:00:00Z")


def test_observe_deceased_animal_refused(store: Store, clinic: dict[str, int]) -> None:
    chart = start_chart(store, clinic, started_at="2026-01-05T10:00:00Z")
    # A death backdated before the chart started cannot auto-close it.
    record_death(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        manner="natural",
        died_at="2026-01-05T09:45:00Z",
        recorded_by=clinic["veterinarian_id"],
    )
    assert critical_care.get_chart(store, chart["id"])["status"] == "active"
    with pytest.raises(InvalidStateError, match="deceased"):
        observe(store, clinic, chart["id"], observed_at="2026-01-05T10:30:00Z")


def test_quality_mismatch_and_branch_blockers(store: Store, clinic: dict[str, int]) -> None:
    admission = admit(store, clinic)
    second = create_second_animal(store, clinic)
    # The domain refuses this link; raw SQL seeds the corruption the
    # quality check exists to detect.
    raw_sql(
        store,
        "INSERT INTO triage_assessments (animal_id, branch_id, assessed_by,"
        " assessed_at, presenting_complaint, category, disposition,"
        " disposition_at, admission_id, created_by, created_at)"
        " VALUES (?, 1, ?, ?, 'limp', 3, 'admit', ?, ?, 'reception', ?)",
        (int(second["id"]), clinic["nurse_id"], ASSESSED, ASSESSED, admission["id"], ASSESSED),
    )
    findings = quality_findings(store, "triage_admission_mismatch")
    assert [f["entity_id"] for f in findings] == [1]
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    pending = assess(store, clinic, branch="NORTH")
    with pytest.raises(InvalidStateError, match="undispositioned triage"):
        deactivate_branch(store, actor=ACTOR, ref="NORTH")
    triage_lifecycle.set_disposition(
        store,
        actor=ACTOR,
        assessment_id=pending["id"],
        disposition="refer",
        disposition_at="2026-01-05T09:10:00Z",
    )
    chart = start_chart(store, clinic, branch="NORTH")
    with pytest.raises(InvalidStateError, match="active monitoring"):
        deactivate_branch(store, actor=ACTOR, ref="NORTH")
    critical_care.close_chart(
        store,
        actor=ACTOR,
        chart_id=chart["id"],
        closed_by=clinic["nurse_id"],
        reason="done",
        closed_at="2026-01-05T10:00:00Z",
    )
    assert deactivate_branch(store, actor=ACTOR, ref="NORTH")["status"] == "inactive"


def test_export_health_and_migration_37(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    row = assess(store, clinic, disposition="treat_and_discharge")
    chart = start_chart(store, clinic)
    observe(store, clinic, chart["id"])
    assert store.schema_version == 37 and row["disposition_at"] == ASSESSED
    health = health_report(store)
    assert health["status"] == "ok"
    assert health["counts"]["triage_assessments"] == 1
    assert health["counts"]["monitoring_charts"] == 1
    assert health["counts"]["monitoring_observations"] == 1
    assert_export_only(
        store,
        tmp_path,
        ("triage_assessments", "monitoring_charts", "monitoring_observations"),
    )
    path = tmp_path / "old.db"
    seed_legacy_owner(database_at_schema(path, 36))
    with Store(path) as upgraded:
        assert upgraded.schema_version == 37
        assert {
            "triage_assessments",
            "monitoring_charts",
            "monitoring_observations",
        } <= table_names(upgraded)


def test_triage_flow_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    seed_cli_clinic(db)

    def run(*argv: str) -> Any:
        return ok_json_as(db, ACTOR, capsys, *argv)

    row = run(
        "triage",
        "assess",
        "--animal-id",
        "1",
        "--assessed-by",
        "1",
        "--presenting-complaint",
        "collapsed",
        "--category",
        "2",
        "--assessed-at",
        ASSESSED,
        "--heart-rate",
        "170",
        "--pain-score",
        "6",
        "--mucous-membrane",
        "pale",
        "--crt-seconds",
        "2.5",
    )
    assert row["id"] == 1 and row["category_colour"] == "orange"
    overdue = run("triage", "reassessment-overdue", "--as-of", "2026-01-05T10:00:00Z")
    assert [r["minutes_overdue"] for r in overdue] == [30]
    assert (
        run(
            "triage",
            "disposition",
            "1",
            "--disposition",
            "admit",
            "--disposition-at",
            "2026-01-05T09:20:00Z",
        )["disposition"]
        == "admit"
    )
    assert run("triage", "show", "1")["disposition"] == "admit"
    assert run("triage", "list", "--pending-only") == []
    assert run("triage", "summary")[1]["admitted"] == 1
    chart = run(
        "critical-care",
        "chart-start",
        "--animal-id",
        "1",
        "--started-by",
        "1",
        "--interval-minutes",
        "30",
        "--started-at",
        "2026-01-05T09:30:00Z",
    )
    assert chart["id"] == 1 and chart["next_due_at"] == "2026-01-05T10:00:00Z"
    run(
        "critical-care",
        "observe",
        "1",
        "--observer-id",
        "1",
        "--observed-at",
        "2026-01-05T09:30:00Z",
        "--heart-rate",
        "120",
        "--pain-score",
        "3",
        "--systolic-bp",
        "110",
        "--diastolic-bp",
        "70",
    )
    run(
        "critical-care",
        "observe",
        "1",
        "--observer-id",
        "1",
        "--observed-at",
        "2026-01-05T10:00:00Z",
        "--heart-rate",
        "130",
        "--pain-score",
        "4",
    )
    trend = run("critical-care", "trend", "1")
    assert trend["heart_rate"]["avg"] == 125.0 and trend["deterioration"] is False
    assert len(run("critical-care", "observations", "1")) == 2
    assert run("critical-care", "chart-show", "1")["chart"]["observation_count"] == 2
    assert run("critical-care", "chart-list", "--status", "active")[0]["id"] == 1
    overdue_charts = run("critical-care", "overdue", "--as-of", "2026-01-05T11:00:00Z")
    assert [r["minutes_overdue"] for r in overdue_charts] == [30]
    assert run("critical-care", "summary", "--as-of", "2026-01-05T11:00:00Z")[0]["overdue"] == 1
    assert (
        run(
            "critical-care",
            "chart-close",
            "1",
            "--closed-by",
            "1",
            "--reason",
            "stable",
            "--closed-at",
            "2026-01-05T11:00:00Z",
        )["status"]
        == "closed"
    )
    exported = tmp_path / "triage.json"
    run("export", "triage_assessments", "--format", "json", "--out", str(exported))
    assert json.loads(exported.read_text(encoding="utf-8"))[0]["category"] == 2
    code, err = err_cli_as(
        db,
        ACTOR,
        capsys,
        "triage",
        "assess",
        "--animal-id",
        "1",
        "--assessed-by",
        "1",
        "--presenting-complaint",
        "limp",
        "--category",
        "9",
    )
    assert code == 2 and "category" in err
