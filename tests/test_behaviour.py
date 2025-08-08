"""Behaviour: assessments, training plans, sessions, incidents."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    ACTOR,
    assert_export_only,
    create_inactive_veterinarian,
    database_at_schema,
    err_cli_as,
    ok_cli_as,
    ok_json_as,
    raw_sql,
    seed_cli_clinic,
    seed_legacy_owner,
    table_names,
)
from vetora.behaviour import (
    DIMENSIONS,
    assessment_trend,
    get_assessment,
    list_assessments,
    record_assessment,
)
from vetora.behaviour_incidents import (
    get_incident,
    list_incidents,
    report_incident,
    resolve_incident,
)
from vetora.behaviour_progress import training_progress
from vetora.behaviour_training import (
    change_training_plan_status,
    create_training_plan,
    get_training_plan,
    list_training_plans,
    list_training_sessions,
    log_training_session,
    overdue_training_plans,
)
from vetora.boarding import create_kennel, reserve_stay
from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from vetora.health import health_report
from vetora.results_behaviour import (
    BehaviourAssessment,
    BehaviourIncident,
    BehaviourTrend,
    OverdueTrainingPlan,
    TrainingPlan,
    TrainingProgress,
    TrainingSession,
)
from vetora.service_bookings import book_service
from vetora.services import create_service_area
from vetora.store import Store


def assess(store: Store, clinic: dict[str, int], **kw: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "assessed_by": clinic["nurse_id"],
        "assessed_on": "2026-01-10",
        "context": "clinic",
        "fear_score": 4,
        "aggression_score": 2,
        "anxiety_score": 3,
        "sociability_score": 2,
        "handling_score": 3,
        **kw,
    }
    return dict(record_assessment(store, **values))


def plan(store: Store, clinic: dict[str, int], **kw: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "trainer_id": clinic["nurse_id"],
        "goal": "calm handling",
        "method": "desensitisation",
        "starts_on": "2026-01-05",
        "review_on": "2026-02-05",
        **kw,
    }
    return dict(create_training_plan(store, **values))


def session(store: Store, clinic: dict[str, int], plan_id: int, **kw: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "plan_id": plan_id,
        "session_on": "2026-01-06",
        "duration_minutes": 30,
        "exercises": "paw handling",
        "score": 5,
        "trainer_id": clinic["nurse_id"],
        **kw,
    }
    return dict(log_training_session(store, **values))


def incident(store: Store, clinic: dict[str, int], **kw: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "occurred_at": "2026-01-10T10:00:00Z",
        "kind": "lunge",
        "severity": 2,
        "reported_by": clinic["nurse_id"],
        **kw,
    }
    return dict(report_incident(store, **values))


def daycare(store: Store, clinic: dict[str, int], area_id: int) -> dict[str, Any]:
    return dict(
        book_service(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            area_id=area_id,
            starts_at="2026-03-01T09:00:00Z",
            ends_at="2026-03-01T17:00:00Z",
        )
    )


def test_assessment_record_list_and_bounds(store: Store, clinic: dict[str, int]) -> None:
    first = assess(store, clinic, notes="  trembling  ")
    assert first["animal_name"] == "Biscuit" and first["assessed_by_name"] == "Alan Turing"
    assert first["notes"] == "trembling" and first["fear_score"] == 4
    assess(store, clinic, assessed_on="2026-01-20", context="home", fear_score=1)
    assert [row["context"] for row in list_assessments(store)] == ["clinic", "home"]
    home = list_assessments(store, animal_id=clinic["animal_id"], context="home")
    assert len(home) == 1 and home[0]["fear_score"] == 1
    assert get_assessment(store, first["id"])["id"] == first["id"]
    for dimension in DIMENSIONS:
        for bad in (-1, 6, True):
            with pytest.raises(ValidationError, match=f"{dimension} score"):
                assess(store, clinic, **{f"{dimension}_score": bad})
    with pytest.raises(ValidationError, match="context"):
        assess(store, clinic, context="park")
    with pytest.raises(ValidationError, match="future"):
        assess(store, clinic, assessed_on="2999-01-01")
    with pytest.raises(NotFoundError, match="animal 99"):
        assess(store, clinic, animal_id=99)
    with pytest.raises(InvalidStateError, match="inactive"):
        assess(store, clinic, assessed_by=int(create_inactive_veterinarian(store)["id"]))
    with pytest.raises(ValidationError, match="limit"):
        list_assessments(store, limit=0)


def test_assessment_trend_math_and_contexts(store: Store, clinic: dict[str, int]) -> None:
    empty = assessment_trend(store, animal_id=clinic["animal_id"])
    assert empty["assessments"] == 0 and empty["fear"]["average"] is None
    assert empty["fear"]["change"] is None and empty["latest_assessed_on"] is None
    assess(store, clinic, assessed_on="2026-01-01", fear_score=4, sociability_score=1)
    assess(store, clinic, assessed_on="2026-02-01", fear_score=3, sociability_score=2)
    assess(store, clinic, assessed_on="2026-03-01", fear_score=1, sociability_score=4)
    assess(store, clinic, assessed_on="2026-03-02", context="home", fear_score=0)
    trend = assessment_trend(store, animal_id=clinic["animal_id"], context="clinic")
    assert trend["assessments"] == 3 and trend["context"] == "clinic"
    assert trend["first_assessed_on"] == "2026-01-01"
    assert trend["latest_assessed_on"] == "2026-03-01"
    assert trend["fear"] == {
        "first": 4,
        "latest": 1,
        "minimum": 1,
        "maximum": 4,
        "average": 2.67,
        "change": -3,
    }
    assert trend["sociability"]["change"] == 3
    assert trend["aggression"]["change"] == 0
    overall = assessment_trend(store, animal_id=clinic["animal_id"])
    assert overall["assessments"] == 4 and overall["fear"]["latest"] == 0
    with pytest.raises(NotFoundError, match="animal 99"):
        assessment_trend(store, animal_id=99)
    with pytest.raises(ValidationError, match="context"):
        assessment_trend(store, animal_id=clinic["animal_id"], context="park")


def test_training_plan_rules_and_status_machine(store: Store, clinic: dict[str, int]) -> None:
    created = plan(store, clinic)
    assert created["status"] == "active" and created["sessions"] == 0
    assert created["average_score"] is None and created["trainer_name"] == "Alan Turing"
    with pytest.raises(ConflictError, match="one open plan per goal"):
        plan(store, clinic, goal="Calm Handling")
    other = plan(store, clinic, goal="loose lead", method="positive_reinforcement")
    paused = change_training_plan_status(
        store, actor=ACTOR, plan_id=other["id"], new_status="paused"
    )
    assert paused["status"] == "paused"
    with pytest.raises(ConflictError, match="one open plan per goal"):
        plan(store, clinic, goal="loose lead")
    with pytest.raises(InvalidStateError, match="cannot become paused"):
        change_training_plan_status(store, actor=ACTOR, plan_id=other["id"], new_status="paused")
    resumed = change_training_plan_status(
        store, actor=ACTOR, plan_id=other["id"], new_status="active"
    )
    assert resumed["status"] == "active"
    done = change_training_plan_status(
        store, actor=ACTOR, plan_id=created["id"], new_status="completed"
    )
    assert done["status"] == "completed"
    with pytest.raises(InvalidStateError, match="final"):
        change_training_plan_status(store, actor=ACTOR, plan_id=created["id"], new_status="active")
    replacement = plan(store, clinic)
    assert replacement["id"] != created["id"]
    cancelled = change_training_plan_status(
        store, actor=ACTOR, plan_id=replacement["id"], new_status="cancelled"
    )
    assert cancelled["status"] == "cancelled"
    with pytest.raises(ValidationError, match="review on"):
        plan(store, clinic, goal="recall", review_on="2026-01-01")
    with pytest.raises(ValidationError, match="method"):
        plan(store, clinic, goal="recall", method="flooding")
    with pytest.raises(ValidationError, match="goal"):
        plan(store, clinic, goal="  ")
    with pytest.raises(InvalidStateError, match="inactive"):
        plan(
            store, clinic, goal="recall", trainer_id=int(create_inactive_veterinarian(store)["id"])
        )
    listed = list_training_plans(store, animal_id=clinic["animal_id"], status="active")
    assert [row["goal"] for row in listed] == ["loose lead"]
    by_trainer = list_training_plans(store, trainer_id=clinic["nurse_id"])
    assert len(by_trainer) == 3
    assert get_training_plan(store, other["id"])["goal"] == "loose lead"


def test_resume_refuses_when_another_open_plan_took_the_goal(
    store: Store, clinic: dict[str, int]
) -> None:
    first = plan(store, clinic)
    change_training_plan_status(store, actor=ACTOR, plan_id=first["id"], new_status="completed")
    second = plan(store, clinic)
    change_training_plan_status(store, actor=ACTOR, plan_id=second["id"], new_status="paused")
    # The domain never lets two open plans share a goal; write the
    # clash raw to prove resume re-checks rather than trusting it.
    raw_sql(store, "UPDATE training_plans SET status = 'active' WHERE id = ?", (first["id"],))
    with pytest.raises(ConflictError, match="one open plan per goal"):
        change_training_plan_status(store, actor=ACTOR, plan_id=second["id"], new_status="active")


def test_overdue_training_plan_reviews(store: Store, clinic: dict[str, int]) -> None:
    plan(store, clinic)
    paused = plan(store, clinic, goal="loose lead", review_on="2026-01-20")
    change_training_plan_status(store, actor=ACTOR, plan_id=paused["id"], new_status="paused")
    closed = plan(store, clinic, goal="recall", review_on="2026-01-15")
    change_training_plan_status(store, actor=ACTOR, plan_id=closed["id"], new_status="completed")
    assert overdue_training_plans(store, as_of="2026-01-19") == []
    overdue = overdue_training_plans(store, as_of="2026-02-10")
    assert [(row["goal"], row["days_overdue"]) for row in overdue] == [
        ("loose lead", 21),
        ("calm handling", 5),
    ]
    with pytest.raises(ValidationError, match="limit"):
        overdue_training_plans(store, as_of="2026-02-10", limit=0)


def test_training_session_gating_and_bounds(store: Store, clinic: dict[str, int]) -> None:
    created = plan(store, clinic)
    logged = session(store, clinic, created["id"], trainer_id=clinic["veterinarian_id"])
    assert logged["trainer_name"] == "Grace Hopper" and logged["goal"] == "calm handling"
    assert len(list_training_sessions(store, plan_id=created["id"])) == 1
    for changes, match in (
        ({"session_on": "2999-01-01"}, "future"),
        ({"session_on": "2026-01-01"}, "before the plan starts"),
        ({"duration_minutes": 4}, "duration minutes"),
        ({"duration_minutes": 241}, "duration minutes"),
        ({"score": -1}, "score"),
        ({"score": 11}, "score"),
        ({"exercises": " "}, "exercises"),
    ):
        with pytest.raises(ValidationError, match=match):
            session(store, clinic, created["id"], **changes)
    with pytest.raises(InvalidStateError, match="inactive"):
        session(
            store, clinic, created["id"], trainer_id=int(create_inactive_veterinarian(store)["id"])
        )
    change_training_plan_status(store, actor=ACTOR, plan_id=created["id"], new_status="paused")
    with pytest.raises(InvalidStateError, match="only while a plan is active"):
        session(store, clinic, created["id"])
    change_training_plan_status(store, actor=ACTOR, plan_id=created["id"], new_status="completed")
    with pytest.raises(InvalidStateError, match="completed"):
        session(store, clinic, created["id"])
    with pytest.raises(NotFoundError, match="training plan 99"):
        list_training_sessions(store, plan_id=99)


def test_training_progress_math(store: Store, clinic: dict[str, int]) -> None:
    created = plan(store, clinic)
    empty = training_progress(store, plan_id=created["id"])
    assert empty["sessions"] == 0 and empty["average_score"] is None
    assert empty["improvement"] is None and empty["slope_per_session"] is None
    session(store, clinic, created["id"], session_on="2026-01-06", score=2)
    single = training_progress(store, plan_id=created["id"])
    assert single["first_three_average"] == 2.0 and single["improvement"] == 0.0
    assert single["slope_per_session"] is None
    for day, score in ((7, 3), (8, 4), (9, 6), (10, 7), (11, 8)):
        session(store, clinic, created["id"], session_on=f"2026-01-{day:02d}", score=score)
    progress = training_progress(store, plan_id=created["id"])
    assert progress["sessions"] == 6 and progress["total_minutes"] == 180
    assert progress["average_score"] == 5.0
    assert progress["first_three_average"] == 3.0 and progress["last_three_average"] == 7.0
    assert progress["improvement"] == 4.0 and progress["slope_per_session"] == 1.2571
    assert progress["first_session_on"] == "2026-01-06"
    assert progress["last_session_on"] == "2026-01-11"
    summary = get_training_plan(store, created["id"])
    assert summary["sessions"] == 6 and summary["average_score"] == 5.0


def test_incident_severity_follow_up_and_resolution(store: Store, clinic: dict[str, int]) -> None:
    minor = incident(store, clinic)
    assert minor["open"] is True and minor["follow_up_required"] is False
    resolved = resolve_incident(
        store, actor=ACTOR, incident_id=minor["id"], resolved_by=clinic["nurse_id"]
    )
    assert resolved["open"] is False and resolved["resolved_by_name"] == "Alan Turing"
    with pytest.raises(InvalidStateError, match="already resolved"):
        resolve_incident(store, actor=ACTOR, incident_id=minor["id"], resolved_by=1)
    with pytest.raises(ValidationError, match="requires follow-up"):
        incident(store, clinic, kind="bite", severity=4)
    severe = incident(store, clinic, kind="bite", severity=5, follow_up_required=True)
    assert severe["follow_up_required"] is True
    with pytest.raises(ValidationError, match="cannot be resolved by its reporter"):
        resolve_incident(
            store, actor=ACTOR, incident_id=severe["id"], resolved_by=clinic["nurse_id"]
        )
    with pytest.raises(ValidationError, match="before the incident"):
        resolve_incident(
            store,
            actor=ACTOR,
            incident_id=severe["id"],
            resolved_by=clinic["veterinarian_id"],
            at="2026-01-09T10:00:00Z",
        )
    with pytest.raises(ValidationError, match="future"):
        resolve_incident(
            store,
            actor=ACTOR,
            incident_id=severe["id"],
            resolved_by=clinic["veterinarian_id"],
            at="2999-01-01T10:00:00Z",
        )
    closed = resolve_incident(
        store,
        actor=ACTOR,
        incident_id=severe["id"],
        resolved_by=clinic["veterinarian_id"],
        at="2026-01-12T10:00:00Z",
        resolution="handling plan revised",
    )
    assert closed["resolution"] == "handling plan revised"
    for changes, match in (
        ({"severity": 0}, "severity"),
        ({"severity": 6}, "severity"),
        ({"kind": "growl"}, "kind"),
        ({"occurred_at": "2999-01-01T10:00:00Z"}, "future"),
    ):
        with pytest.raises(ValidationError, match=match):
            incident(store, clinic, **changes)
    with pytest.raises(InvalidStateError, match="inactive"):
        incident(store, clinic, reported_by=int(create_inactive_veterinarian(store)["id"]))
    open_rows = list_incidents(store, animal_id=clinic["animal_id"], open_only=True)
    assert open_rows == []
    bites = list_incidents(store, kind="bite")
    assert len(bites) == 1 and get_incident(store, bites[0]["id"])["severity"] == 5


def test_open_severe_incident_blocks_boarding_and_services(
    store: Store, clinic: dict[str, int]
) -> None:
    kennel = create_kennel(store, actor=ACTOR, name="Kennel 1", capacity=2)
    area = create_service_area(store, actor=ACTOR, name="Daycare", kind="daycare", capacity=5)
    incident(store, clinic, severity=3, follow_up_required=True)
    stay = reserve_stay(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        kennel_id=int(kennel["id"]),
        starts_at="2026-02-01T09:00:00Z",
        ends_at="2026-02-03T09:00:00Z",
    )
    assert stay["status"] == "reserved"
    severe = incident(
        store,
        clinic,
        kind="bite",
        severity=4,
        follow_up_required=True,
        occurred_at="2026-01-11T10:00:00Z",
    )
    with pytest.raises(ConflictError, match="resolve it before a boarding booking"):
        reserve_stay(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            kennel_id=int(kennel["id"]),
            starts_at="2026-03-01T09:00:00Z",
            ends_at="2026-03-03T09:00:00Z",
        )
    with pytest.raises(ConflictError, match="resolve it before a service booking"):
        daycare(store, clinic, int(area["id"]))
    resolve_incident(
        store,
        actor=ACTOR,
        incident_id=severe["id"],
        resolved_by=clinic["veterinarian_id"],
        at="2026-01-12T10:00:00Z",
    )
    booking = daycare(store, clinic, int(area["id"]))
    assert booking["status"] == "booked"


def test_result_key_pins_export_and_health(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    recorded = assess(store, clinic)
    trend = assessment_trend(store, animal_id=clinic["animal_id"])
    created = plan(store, clinic)
    logged = session(store, clinic, created["id"])
    progress = training_progress(store, plan_id=created["id"])
    overdue = overdue_training_plans(store, as_of="2026-02-10")
    reported = incident(store, clinic)
    assert set(recorded) == set(BehaviourAssessment.__annotations__)
    assert set(trend) == set(BehaviourTrend.__annotations__)
    assert set(created) == set(TrainingPlan.__annotations__)
    assert set(logged) == set(TrainingSession.__annotations__)
    assert set(progress) == set(TrainingProgress.__annotations__)
    assert set(overdue[0]) == set(OverdueTrainingPlan.__annotations__)
    assert set(reported) == set(BehaviourIncident.__annotations__)
    assert_export_only(
        store,
        tmp_path,
        (
            "behaviour_assessments",
            "training_plans",
            "training_sessions",
            "behaviour_incidents",
        ),
    )
    counts = health_report(store)["counts"]
    assert counts["behaviour_assessments"] == counts["training_plans"] == 1
    assert counts["training_sessions"] == counts["behaviour_incidents"] == 1


def test_behaviour_cli_json_and_exit_codes(tmp_path: Path, capsys: Any) -> None:
    db = tmp_path / "clinic.db"
    seed_cli_clinic(db)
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
    assess_argv = (
        "behaviour-assessment",
        "record",
        "--animal-id",
        "1",
        "--assessed-by",
        "2",
        "--assessed-on",
        "2026-01-10",
        "--context",
        "clinic",
        "--fear",
        "4",
        "--aggression",
        "2",
        "--anxiety",
        "3",
        "--sociability",
        "2",
        "--handling",
        "3",
    )
    recorded = ok_json_as(db, ACTOR, capsys, *assess_argv)
    assert isinstance(recorded, dict) and recorded["fear_score"] == 4
    trend = ok_json_as(db, ACTOR, capsys, "behaviour-assessment", "trend", "--animal-id", "1")
    assert isinstance(trend, dict) and trend["fear"]["latest"] == 4
    created = ok_json_as(
        db,
        ACTOR,
        capsys,
        "training-plan",
        "add",
        "--animal-id",
        "1",
        "--trainer-id",
        "2",
        "--goal",
        "calm handling",
        "--method",
        "desensitisation",
        "--starts-on",
        "2026-01-05",
        "--review-on",
        "2026-02-05",
    )
    assert isinstance(created, dict) and created["status"] == "active"
    logged = ok_json_as(
        db,
        ACTOR,
        capsys,
        "training-session",
        "log",
        "--plan-id",
        "1",
        "--session-on",
        "2026-01-06",
        "--duration-minutes",
        "30",
        "--exercises",
        "paw handling",
        "--score",
        "6",
        "--trainer-id",
        "2",
    )
    assert isinstance(logged, dict) and logged["score"] == 6
    progress = ok_json_as(db, ACTOR, capsys, "training-plan", "progress", "1")
    assert isinstance(progress, dict) and progress["average_score"] == 6.0
    assert json.loads(json.dumps(progress)) == progress
    overdue = ok_json_as(db, ACTOR, capsys, "training-plan", "overdue", "--as-of", "2026-02-10")
    assert isinstance(overdue, list) and overdue[0]["days_overdue"] == 5
    reported = ok_json_as(
        db,
        ACTOR,
        capsys,
        "behaviour-incident",
        "report",
        "--animal-id",
        "1",
        "--occurred-at",
        "2026-01-10T10:00:00Z",
        "--kind",
        "bite",
        "--severity",
        "4",
        "--reported-by",
        "2",
        "--follow-up",
    )
    assert isinstance(reported, dict) and reported["open"] is True
    code, err = err_cli_as(
        db, ACTOR, capsys, "behaviour-incident", "resolve", "1", "--resolved-by", "2"
    )
    assert code == 2 and "reporter" in err
    resolved = ok_json_as(
        db,
        ACTOR,
        capsys,
        "behaviour-incident",
        "resolve",
        "1",
        "--resolved-by",
        "1",
        "--at",
        "2026-01-12T10:00:00Z",
    )
    assert isinstance(resolved, dict) and resolved["open"] is False
    ok_cli_as(db, ACTOR, "training-plan", "pause", "1")
    ok_cli_as(db, ACTOR, "training-plan", "resume", "1")
    ok_cli_as(db, ACTOR, "training-plan", "complete", "1")
    code, err = err_cli_as(db, ACTOR, capsys, "training-plan", "show", "99")
    assert code == 1 and "does not exist" in err
    bad_argv = (*assess_argv[:11], "9", *assess_argv[12:])
    code, err = err_cli_as(db, ACTOR, capsys, *bad_argv)
    assert code == 2 and "fear score" in err


def test_migration_32_upgrades_a_schema_31_database(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    connection = database_at_schema(path, 31)
    seed_legacy_owner(connection)
    with Store(path) as upgraded:
        assert upgraded.schema_version == 33
        behaviour_tables = set(
            "behaviour_assessments training_plans training_sessions" " behaviour_incidents".split()
        )
        assert behaviour_tables <= table_names(upgraded)
        owner = upgraded.connection.execute("SELECT full_name FROM owners WHERE id = 1").fetchone()
        assert owner[0] == "Ada"
        assert health_report(upgraded)["counts"]["training_plans"] == 0
