"""Clinical incidents: review, corrective actions, quality, CLI."""

from __future__ import annotations

from pathlib import Path

import pytest

from pawkeeper.branches import create_branch
from pawkeeper.errors import (
    InvalidStateError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from pawkeeper.health import health_report
from pawkeeper.incident_reporting import (
    branch_incident_summary,
    harm_incident_summary,
    incident_action_owner_workload,
    incident_review_timeliness,
    overdue_incident_actions,
    type_incident_summary,
    unreviewed_incidents,
)
from pawkeeper.incidents import (
    INCIDENT_TYPES,
    complete_incident_action,
    complete_incident_actions,
    get_incident,
    get_incident_action,
    list_incident_actions,
    list_incidents,
    review_incident,
)
from pawkeeper.permissions import authorize, create_actor, set_strict_actor
from pawkeeper.results_complaints import (
    BranchIncidentReviewTimeliness,
    BranchIncidentSummary,
    HarmIncidentSummary,
    IncidentAction,
    IncidentActionOwnerWorkload,
    IncidentReport,
    OverdueIncidentAction,
    TypeIncidentSummary,
    UnreviewedIncident,
)
from pawkeeper.store import Store
from tests.conftest import (
    ACTOR,
    assert_export_only,
    create_inactive_veterinarian,
    database_at_schema,
    err_cli_as,
    ok_json_as,
    quality_findings,
    raw_sql,
    seed_legacy_owner,
    seeded_cli_db,
    table_names,
)
from tests.test_complaints import action, complaint, incident, survey


def test_incident_report_list_and_key_pin(store: Store, clinic: dict[str, int]) -> None:
    row = incident(store, clinic, contributing_factors="Similar packaging")
    assert set(row) == set(IncidentReport.__annotations__)
    assert row["status"] == "open" and row["reporter_name"] == "Alan Turing"
    assert row["open_actions"] == 0 and row["reviewer_name"] is None
    assert get_incident(store, 1)["contributing_factors"] == "Similar packaging"
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    incident(
        store,
        clinic,
        branch="NORTH",
        incident_type="escape",
        harm_level="near_miss",
        animal_id=None,
        occurred_at="2026-06-02T08:00:00Z",
    )
    assert [i["id"] for i in list_incidents(store)] == [1, 2]
    assert [i["id"] for i in list_incidents(store, branch="NORTH")] == [2]
    assert [i["id"] for i in list_incidents(store, harm_level="moderate")] == [1]
    assert [i["id"] for i in list_incidents(store, incident_type="escape")] == [2]
    assert [i["id"] for i in list_incidents(store, status="open", animal_id=1)] == [1]
    assert [i["id"] for i in list_incidents(store, reported_by=clinic["nurse_id"])] == [1, 2]
    with pytest.raises(NotFoundError, match="incident report 99"):
        get_incident(store, 99)
    with pytest.raises(ValidationError, match="status must be one of"):
        list_incidents(store, status="bogus")
    with pytest.raises(ValidationError, match="harm level must be one of"):
        list_incidents(store, harm_level="bogus")
    with pytest.raises(ValidationError, match="incident type must be one of"):
        list_incidents(store, incident_type="bogus")


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"incident_type": "bogus"}, "incident type must be one of"),
        ({"harm_level": "bogus"}, "harm level must be one of"),
        ({"description": " "}, "description"),
        ({"reported_by": 99}, "staff member 99"),
        ({"animal_id": 99}, "animal 99"),
        ({"occurred_at": "2999-01-01T00:00:00Z"}, "future"),
        ({"branch": "NOWHERE"}, "branch"),
    ],
)
def test_incident_validation(
    store: Store, clinic: dict[str, int], overrides: dict[str, object], match: str
) -> None:
    with pytest.raises((ValidationError, NotFoundError), match=match):
        incident(store, clinic, **overrides)
    former = create_inactive_veterinarian(store)
    with pytest.raises(InvalidStateError, match="inactive"):
        incident(store, clinic, reported_by=former["id"])


def test_incident_review_segregation_and_stamps(store: Store, clinic: dict[str, int]) -> None:
    incident(store, clinic, harm_level="severe")
    # Severe harm: the reporter cannot review their own incident.
    with pytest.raises(ValidationError, match="independent reviewer"):
        review_incident(store, actor="manager", incident_id=1, reviewer_id=clinic["nurse_id"])
    with pytest.raises(ValidationError, match="before the incident occurred"):
        review_incident(
            store,
            actor="manager",
            incident_id=1,
            reviewer_id=clinic["veterinarian_id"],
            at="2026-05-01T09:00:00Z",
        )
    reviewed = review_incident(
        store,
        actor="manager",
        incident_id=1,
        reviewer_id=clinic["veterinarian_id"],
        review_notes="Discussed at governance",
        at="2026-06-11T09:00:00Z",
    )
    assert reviewed["status"] == "reviewed"
    assert reviewed["reviewer_name"] == "Grace Hopper"
    assert reviewed["reviewed_at"] == "2026-06-11T09:00:00Z"
    with pytest.raises(InvalidStateError, match="cannot become reviewed"):
        review_incident(
            store,
            actor="manager",
            incident_id=1,
            reviewer_id=clinic["veterinarian_id"],
        )
    # Moderate harm may be reviewed by the reporter.
    incident(store, clinic, occurred_at="2026-06-03T08:00:00Z")
    own = review_incident(store, actor="manager", incident_id=2, reviewer_id=clinic["nurse_id"])
    assert own["status"] == "reviewed"


def test_incident_actions_lifecycle(store: Store, clinic: dict[str, int]) -> None:
    incident(store, clinic)
    row = action(store, clinic)
    assert set(row) == set(IncidentAction.__annotations__)
    assert row["status"] == "open" and row["owner_name"] == "Alan Turing"
    assert get_incident(store, 1)["open_actions"] == 1
    assert get_incident_action(store, 1)["due_on"] == "2026-06-05"
    assert [a["id"] for a in list_incident_actions(store, incident_id=1)] == [1]
    assert [a["id"] for a in list_incident_actions(store, status="open")] == [1]
    assert list_incident_actions(store, status="completed") == []
    assert [a["id"] for a in list_incident_actions(store, owner_staff_id=clinic["nurse_id"])] == [1]
    with pytest.raises(NotFoundError, match="incident action 99"):
        get_incident_action(store, 99)
    with pytest.raises(ValidationError, match="status must be one of"):
        list_incident_actions(store, status="bogus")
    with pytest.raises(ValidationError, match="before the incident occurred"):
        action(store, clinic, due_on="2026-05-01")
    with pytest.raises(ValidationError, match="action"):
        action(store, clinic, action=" ")
    # Sign-off needs review first, then no open actions.
    with pytest.raises(InvalidStateError, match="cannot become actions_complete"):
        complete_incident_actions(store, actor="manager", incident_id=1)
    review_incident(
        store,
        actor="manager",
        incident_id=1,
        reviewer_id=clinic["veterinarian_id"],
        at="2026-06-11T09:00:00Z",
    )
    with pytest.raises(InvalidStateError, match="still has 1 open action"):
        complete_incident_actions(store, actor="manager", incident_id=1)
    with pytest.raises(ValidationError, match="before the incident occurred"):
        complete_incident_action(store, actor=ACTOR, action_id=1, completed_on="2026-05-01")
    done = complete_incident_action(store, actor=ACTOR, action_id=1, completed_on="2026-06-12")
    assert done["status"] == "completed" and done["completed_on"] == "2026-06-12"
    with pytest.raises(InvalidStateError, match="already completed"):
        complete_incident_action(store, actor=ACTOR, action_id=1)
    signed = complete_incident_actions(store, actor="manager", incident_id=1)
    assert signed["status"] == "actions_complete" and signed["open_actions"] == 0
    with pytest.raises(InvalidStateError, match="no new action"):
        action(store, clinic, action="Too late")
    # A reviewed incident with no actions signs off directly.
    incident(store, clinic, occurred_at="2026-06-03T08:00:00Z")
    review_incident(store, actor="manager", incident_id=2, reviewer_id=clinic["nurse_id"])
    assert (
        complete_incident_actions(store, actor="manager", incident_id=2)["status"]
        == "actions_complete"
    )


def test_incident_ageing_and_summaries(store: Store, clinic: dict[str, int]) -> None:
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    incident(store, clinic, harm_level="severe")
    action(store, clinic)
    incident(
        store,
        clinic,
        branch="NORTH",
        incident_type="fall",
        harm_level="minor",
        occurred_at="2026-06-09T08:00:00Z",
    )
    overdue = overdue_incident_actions(store, as_of="2026-06-10")
    assert [(a["id"], a["days_overdue"]) for a in overdue] == [(1, 5)]
    assert set(overdue[0]) == set(OverdueIncidentAction.__annotations__)
    assert overdue_incident_actions(store, as_of="2026-06-05") == []
    assert overdue_incident_actions(store, branch="NORTH", as_of="2026-06-10") == []
    assert (
        overdue_incident_actions(store, owner_staff_id=clinic["nurse_id"], as_of="2026-06-10")[0][
            "id"
        ]
        == 1
    )
    waiting = unreviewed_incidents(store, as_of="2026-06-10")
    assert [(i["id"], i["days_open"]) for i in waiting] == [(1, 9)]
    assert set(waiting[0]) == set(UnreviewedIncident.__annotations__)
    assert [i["id"] for i in unreviewed_incidents(store, min_days=1, as_of="2026-06-10")] == [1, 2]
    with pytest.raises(ValidationError, match="min days"):
        unreviewed_incidents(store, min_days=-1)
    harm = harm_incident_summary(store)
    assert [row["harm_level"] for row in harm] == [
        "none",
        "near_miss",
        "minor",
        "moderate",
        "severe",
        "death",
    ]
    assert set(harm[0]) == set(HarmIncidentSummary.__annotations__)
    by_harm = {row["harm_level"]: row for row in harm}
    assert by_harm["severe"]["incidents"] == 1
    assert by_harm["severe"]["open_incidents"] == 1
    assert by_harm["death"]["incidents"] == 0
    june = harm_incident_summary(store, from_date="2026-06-05", to_date="2026-06-30")
    assert {row["harm_level"]: row["incidents"] for row in june}["severe"] == 0
    branches = branch_incident_summary(store, as_of="2026-06-10")
    assert set(branches[0]) == set(BranchIncidentSummary.__annotations__)
    main, north = branches
    assert main["incidents"] == 1 and main["severe_or_death"] == 1
    assert main["unreviewed_over_7_days"] == 1 and main["overdue_actions"] == 1
    assert north["incidents"] == 1 and north["overdue_actions"] == 0
    by_type = type_incident_summary(store)
    assert [row["incident_type"] for row in by_type] == list(INCIDENT_TYPES)
    assert set(by_type[0]) == set(TypeIncidentSummary.__annotations__)
    assert by_type[0]["incidents"] == 1 and by_type[3]["incidents"] == 1
    assert by_type[1]["incidents"] == 0


def test_quality_checks(store: Store, clinic: dict[str, int]) -> None:
    complaint(store, clinic)
    incident(store, clinic, harm_level="death")
    action(store, clinic)
    # At 2026-06-03 noon the acknowledgement SLA (due 06-03 10:00)
    # has just passed; the response SLA and review threshold not.
    findings = quality_findings(
        store, "complaint_acknowledgement_overdue", as_of="2026-06-03T09:00:00Z"
    )
    assert findings == []
    findings = quality_findings(
        store, "complaint_acknowledgement_overdue", as_of="2026-06-03T12:00:00Z"
    )
    assert len(findings) == 1 and "unacknowledged" in str(findings[0]["detail"])
    assert quality_findings(store, "complaint_response_overdue", as_of="2026-06-15T09:00:00Z") == []
    findings = quality_findings(store, "complaint_response_overdue", as_of="2026-06-15T12:00:00Z")
    assert len(findings) == 1 and "no substantive response" in str(findings[0]["detail"])
    # Severe/death unreviewed: exactly seven days is not flagged.
    assert quality_findings(store, "incident_severe_unreviewed", as_of="2026-06-08T08:00:00Z") == []
    findings = quality_findings(store, "incident_severe_unreviewed", as_of="2026-06-08T09:00:00Z")
    assert len(findings) == 1 and findings[0]["severity"] == "error"
    # Reviewing clears it; completing the action clears its check.
    assert (
        len(quality_findings(store, "incident_action_overdue", as_of="2026-06-06T12:00:00Z")) == 1
    )
    review_incident(
        store,
        actor="manager",
        incident_id=1,
        reviewer_id=clinic["veterinarian_id"],
        at="2026-06-09T09:00:00Z",
    )
    assert quality_findings(store, "incident_severe_unreviewed", as_of="2026-06-20T12:00:00Z") == []
    complete_incident_action(store, actor=ACTOR, action_id=1, completed_on="2026-06-09")
    assert quality_findings(store, "incident_action_overdue", as_of="2026-06-20T12:00:00Z") == []


def test_strict_mode_permissions(store: Store, clinic: dict[str, int]) -> None:
    create_actor(store, actor=ACTOR, name="boss", role="admin")
    create_actor(store, actor=ACTOR, name="mgr", role="manager")
    create_actor(store, actor=ACTOR, name="grace", role="veterinarian")
    create_actor(store, actor=ACTOR, name="alan", role="nurse")
    set_strict_actor(store, actor="boss", enabled=True)
    # Logging and reporting are open; responding/closing are not.
    authorize(store, actor="alan", command="complaint", action="add")
    authorize(store, actor="alan", command="incident", action="report")
    authorize(store, actor="alan", command="feedback", action="record")
    with pytest.raises(PermissionDeniedError, match="cannot run 'complaint respond'"):
        authorize(store, actor="grace", command="complaint", action="respond")
    authorize(store, actor="mgr", command="complaint", action="close")
    with pytest.raises(PermissionDeniedError, match="cannot run 'incident review'"):
        authorize(store, actor="alan", command="incident", action="review")
    authorize(store, actor="grace", command="incident", action="review")
    authorize(store, actor="mgr", command="incident", action="complete")
    authorize(store, actor="alan", command="complaint", action="ack-overdue")
    authorize(store, actor="alan", command="incident", action="harm-summary")


def test_cli_end_to_end(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = seeded_cli_db(tmp_path)
    created = ok_json_as(
        db,
        ACTOR,
        capsys,
        "complaint",
        "add",
        "--owner-id",
        "1",
        "--animal-id",
        "1",
        "--category",
        "clinical",
        "--description",
        "Waited two hours",
        "--received-at",
        "2026-06-01T10:00:00Z",
    )
    assert isinstance(created, dict) and created["status"] == "received"
    overdue = ok_json_as(db, ACTOR, capsys, "complaint", "ack-overdue", "--as-of", "2026-06-04")
    assert isinstance(overdue, list) and overdue[0]["days_overdue"] == 1
    ok_json_as(db, ACTOR, capsys, "complaint", "acknowledge", "1", "--at", "2026-06-02T09:00:00Z")
    ok_json_as(
        db,
        "manager",
        capsys,
        "complaint",
        "respond",
        "1",
        "--resolution",
        "Apologised",
        "--at",
        "2026-06-05T09:00:00Z",
    )
    closed = ok_json_as(db, "manager", capsys, "complaint", "close", "1", "--goodwill", "25.00")
    assert isinstance(closed, dict) and closed["goodwill"] == "25.00"
    ok_json_as(
        db,
        ACTOR,
        capsys,
        "feedback",
        "record",
        "--owner-id",
        "1",
        "--rating",
        "5",
        "--nps",
        "10",
        "--source",
        "email",
    )
    ratings = ok_json_as(db, ACTOR, capsys, "feedback", "branch-summary")
    assert isinstance(ratings, list) and ratings[0]["nps"] == 100
    ok_json_as(
        db,
        ACTOR,
        capsys,
        "incident",
        "report",
        "--reported-by",
        "1",
        "--type",
        "medication",
        "--harm",
        "moderate",
        "--description",
        "Dose delayed",
        "--animal-id",
        "1",
        "--occurred-at",
        "2026-06-01T08:00:00Z",
    )
    ok_json_as(
        db,
        ACTOR,
        capsys,
        "incident",
        "action-add",
        "1",
        "--action",
        "Double-check doses",
        "--owner-id",
        "1",
        "--due-on",
        "2026-06-05",
    )
    stale = ok_json_as(db, ACTOR, capsys, "incident", "overdue-actions", "--as-of", "2026-06-10")
    assert isinstance(stale, list) and stale[0]["days_overdue"] == 5
    ok_json_as(
        db,
        "manager",
        capsys,
        "incident",
        "review",
        "1",
        "--reviewer-id",
        "1",
        "--at",
        "2026-06-11T09:00:00Z",
    )
    ok_json_as(
        db, ACTOR, capsys, "incident", "action-complete", "1", "--completed-on", "2026-06-12"
    )
    done = ok_json_as(db, "manager", capsys, "incident", "complete", "1")
    assert isinstance(done, dict) and done["status"] == "actions_complete"
    # Exit codes: invalid state is 1, unusable input is 2.
    code, err = err_cli_as(db, "manager", capsys, "complaint", "close", "1")
    assert code == 1 and "invalid_state" in err
    code, err = err_cli_as(
        db, ACTOR, capsys, "feedback", "record", "--owner-id", "1", "--rating", "9"
    )
    assert code == 2 and "validation_error" in err
    code, _err = err_cli_as(db, ACTOR, capsys, "incident", "show", "99")
    assert code == 1


def test_export_health_and_migration_43(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    complaint(store, clinic)
    survey(store, clinic)
    incident(store, clinic)
    action(store, clinic)
    assert store.schema_version == 46
    health = health_report(store)
    assert health["status"] == "ok"
    assert health["counts"]["complaints"] == 1
    assert health["counts"]["feedback_surveys"] == 1
    assert health["counts"]["incident_reports"] == 1
    assert health["counts"]["incident_actions"] == 1
    assert_export_only(
        store,
        tmp_path,
        ("complaints", "feedback_surveys", "incident_reports", "incident_actions"),
    )
    path = tmp_path / "old.db"
    seed_legacy_owner(database_at_schema(path, 42))
    with Store(path) as upgraded:
        assert upgraded.schema_version == 46
        assert {
            "complaints",
            "feedback_surveys",
            "incident_reports",
            "incident_actions",
        } <= table_names(upgraded)
        # CHECKs mirror the domain rules even for raw writes.
        with pytest.raises(Exception, match="CHECK"):
            raw_sql(
                upgraded,
                "INSERT INTO feedback_surveys (owner_id, branch_id, rating,"
                " submitted_at, created_by, created_at)"
                " VALUES (1, 1, 9, '2026-06-01T00:00:00Z', 'raw',"
                " '2026-06-01T00:00:00Z')",
            )
        with pytest.raises(Exception, match="CHECK"):
            raw_sql(
                upgraded,
                "INSERT INTO complaints (owner_id, branch_id, received_at,"
                " channel, category, description, status,"
                " acknowledgement_due_at, response_due_at, created_by,"
                " created_at) VALUES (1, 1, '2026-06-01T00:00:00Z', 'phone',"
                " 'clinical', 'x', 'closed', '2026-06-03T00:00:00Z',"
                " '2026-06-15T00:00:00Z', 'raw', '2026-06-01T00:00:00Z')",
            )
        raw_sql(
            upgraded,
            "INSERT INTO staff (id, branch_id, full_name, role, email,"
            " created_at) VALUES (1, 1, 'Grace', 'veterinarian',"
            " 'grace@example.com', '2026-01-01T00:00:00Z')",
        )
        with pytest.raises(Exception, match="CHECK"):
            raw_sql(
                upgraded,
                "INSERT INTO incident_reports (branch_id, reported_by,"
                " occurred_at, incident_type, harm_level, description,"
                " status, created_by, created_at) VALUES (1, 1,"
                " '2026-06-01T00:00:00Z', 'fall', 'minor', 'x', 'reviewed',"
                " 'raw', '2026-06-01T00:00:00Z')",
            )


def test_audit_trail(store: Store, clinic: dict[str, int]) -> None:
    complaint(store, clinic)
    survey(store, clinic)
    incident(store, clinic)
    action(store, clinic)
    rows = store.connection.execute(
        "SELECT actor, action, entity FROM audit_log"
        " WHERE entity IN ('complaint', 'feedback_survey',"
        " 'incident_report', 'incident_action') ORDER BY id"
    ).fetchall()
    assert [(row[0], row[1], row[2]) for row in rows] == [
        (ACTOR, "create", "complaint"),
        (ACTOR, "create", "feedback_survey"),
        (ACTOR, "create", "incident_report"),
        (ACTOR, "create", "incident_action"),
    ]


def test_incident_workload_and_review_timeliness(store: Store, clinic: dict[str, int]) -> None:
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    incident(store, clinic, harm_level="severe")
    review_incident(
        store,
        actor="manager",
        incident_id=1,
        reviewer_id=clinic["veterinarian_id"],
        at="2026-06-11T08:00:00Z",
    )
    action(store, clinic)
    complete_incident_action(store, actor=ACTOR, action_id=1, completed_on="2026-06-08")
    action(store, clinic, action="Audit the drug fridge", due_on="2026-06-09")
    incident(store, clinic, occurred_at="2026-06-09T08:00:00Z")
    review_incident(
        store,
        actor="manager",
        incident_id=2,
        reviewer_id=clinic["veterinarian_id"],
        at="2026-06-11T08:00:00Z",
    )
    load = incident_action_owner_workload(store, as_of="2026-06-20")
    assert set(load[0]) == set(IncidentActionOwnerWorkload.__annotations__)
    assert len(load) == 1 and load[0]["staff_id"] == clinic["nurse_id"]
    assert load[0]["actions"] == 2 and load[0]["open_actions"] == 1
    assert load[0]["overdue_actions"] == 1 and load[0]["completed"] == 1
    assert load[0]["completed_late"] == 1 and load[0]["on_time_pct"] == 0.0
    assert load[0]["avg_completion_offset_days"] == 3.0
    assert load[0]["next_due_on"] == "2026-06-09"
    assert incident_action_owner_workload(store, branch="NORTH", as_of="2026-06-20") == []
    timing = incident_review_timeliness(store)
    assert set(timing[0]) == set(BranchIncidentReviewTimeliness.__annotations__)
    main = next(row for row in timing if row["branch_code"] == "MAIN")
    assert main["incidents"] == 2 and main["reviewed"] == 2
    assert main["reviewed_within_7d"] == 1 and main["within_7d_pct"] == 50.0
    assert main["avg_review_days"] == 6.0
    assert main["severe_incidents"] == 1 and main["severe_reviewed"] == 1
    assert main["severe_avg_review_days"] == 10.0
    assert main["oldest_unreviewed_at"] is None
    north = next(row for row in timing if row["branch_code"] == "NORTH")
    assert north["incidents"] == 0 and north["within_7d_pct"] is None
    assert north["avg_review_days"] is None and north["severe_avg_review_days"] is None
