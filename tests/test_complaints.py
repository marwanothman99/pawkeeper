"""Complaints and feedback: SLAs, lifecycle, NPS and summaries."""

from __future__ import annotations

from typing import Any

import pytest

from pawkeeper.branches import create_branch
from pawkeeper.complaint_lifecycle import (
    acknowledge_complaint,
    assign_complaint,
    close_complaint,
    escalate_complaint,
    investigate_complaint,
    respond_complaint,
)
from pawkeeper.complaint_reporting import (
    acknowledgement_overdue,
    branch_complaint_summary,
    category_complaint_summary,
    complaint_assignee_workload,
    complaint_sla_summary,
    escalated_ageing,
    repeat_complaint_clients,
    response_overdue,
    severity_complaint_summary,
)
from pawkeeper.complaints import SEVERITIES, create_complaint, get_complaint, list_complaints
from pawkeeper.errors import InvalidStateError, NotFoundError, ValidationError
from pawkeeper.feedback import (
    branch_feedback_distribution,
    branch_feedback_summary,
    detractor_feedback,
    get_feedback,
    list_feedback,
    record_feedback,
    source_feedback_summary,
)
from pawkeeper.incidents import add_incident_action, report_incident
from pawkeeper.registry import create_owner
from pawkeeper.results_complaints import (
    BranchComplaintSla,
    BranchComplaintSummary,
    BranchFeedbackDistribution,
    BranchFeedbackSummary,
    CategoryComplaintSummary,
    Complaint,
    ComplaintAssigneeWorkload,
    EscalatedComplaint,
    FeedbackSurvey,
    OverdueComplaint,
    RepeatComplaintClient,
    SeverityComplaintSummary,
    SourceFeedbackSummary,
)
from pawkeeper.store import Store
from tests.conftest import (
    ACTOR,
    actor_values,
    create_inactive_veterinarian,
    create_second_animal,
)

RECEIVED = "2026-06-01T10:00:00Z"


def complaint(store: Store, clinic: dict[str, int], **overrides: object) -> Any:
    values: dict[str, object] = {
        "owner_id": clinic["owner_id"],
        "animal_id": clinic["animal_id"],
        "category": "clinical",
        "description": "Waited two hours past the appointment",
        "received_at": RECEIVED,
    }
    return create_complaint(store, **actor_values(overrides, **values))  # type: ignore[arg-type]


def survey(store: Store, clinic: dict[str, int], **overrides: object) -> Any:
    values: dict[str, object] = {
        "owner_id": clinic["owner_id"],
        "rating": 5,
        "submitted_at": "2026-06-15T12:00:00Z",
    }
    return record_feedback(store, **actor_values(overrides, **values))  # type: ignore[arg-type]


def incident(store: Store, clinic: dict[str, int], **overrides: object) -> Any:
    values: dict[str, object] = {
        "reported_by": clinic["nurse_id"],
        "incident_type": "medication",
        "harm_level": "moderate",
        "description": "Dose given two hours late",
        "animal_id": clinic["animal_id"],
        "occurred_at": "2026-06-01T08:00:00Z",
    }
    return report_incident(store, **actor_values(overrides, **values))  # type: ignore[arg-type]


def action(store: Store, clinic: dict[str, int], **overrides: object) -> Any:
    values: dict[str, object] = {
        "incident_id": 1,
        "action": "Separate look-alike stock",
        "owner_staff_id": clinic["nurse_id"],
        "due_on": "2026-06-05",
    }
    return add_incident_action(store, **actor_values(overrides, **values))  # type: ignore[arg-type]


def test_complaint_intake_sla_and_key_pin(store: Store, clinic: dict[str, int]) -> None:
    row = complaint(store, clinic, severity="high", channel="email")
    assert set(row) == set(Complaint.__annotations__)
    assert row["status"] == "received" and row["branch_code"] == "MAIN"
    assert row["acknowledgement_due_at"] == "2026-06-03T10:00:00Z"
    assert row["response_due_at"] == "2026-06-15T10:00:00Z"
    assert row["owner_name"] == "Ada Lovelace" and row["animal_name"] == "Biscuit"
    assert row["goodwill"] is None and row["repeat_client"] is False
    assert get_complaint(store, 1)["severity"] == "high"
    # A complaint need not name an animal, and may belong to a
    # branch that has since closed: it records what happened.
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    north = complaint(store, clinic, animal_id=None, branch="NORTH", category="facilities")
    assert north["branch_code"] == "NORTH" and north["animal_name"] is None
    assert [c["id"] for c in list_complaints(store, branch="NORTH")] == [2]
    assert [c["id"] for c in list_complaints(store, category="clinical")] == [1]
    assert [c["id"] for c in list_complaints(store, severity="high", status="received")] == [1]
    assert [c["id"] for c in list_complaints(store, owner_id=1, animal_id=1)] == [1]
    assert list_complaints(store, status="closed") == []
    with pytest.raises(NotFoundError, match="complaint 99"):
        get_complaint(store, 99)
    with pytest.raises(ValidationError, match="positive id"):
        get_complaint(store, 0)
    with pytest.raises(ValidationError, match="status must be one of"):
        list_complaints(store, status="bogus")
    with pytest.raises(ValidationError, match="category must be one of"):
        list_complaints(store, category="bogus")
    with pytest.raises(ValidationError, match="severity must be one of"):
        list_complaints(store, severity="bogus")
    with pytest.raises(ValidationError, match="owner id"):
        list_complaints(store, owner_id=0)


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"category": "bogus"}, "category must be one of"),
        ({"channel": "pigeon"}, "channel must be one of"),
        ({"severity": "dire"}, "severity must be one of"),
        ({"description": "  "}, "description"),
        ({"owner_id": 99}, "owner 99"),
        ({"animal_id": 99}, "animal 99"),
        ({"branch": "NOWHERE"}, "branch"),
        ({"received_at": "2999-01-01T00:00:00Z"}, "future"),
        ({"assigned_to": 99}, "staff member 99"),
    ],
)
def test_complaint_validation(
    store: Store, clinic: dict[str, int], overrides: dict[str, object], match: str
) -> None:
    with pytest.raises((ValidationError, NotFoundError), match=match):
        complaint(store, clinic, **overrides)


def test_complaint_animal_must_belong_to_client(store: Store, clinic: dict[str, int]) -> None:
    other = create_owner(store, actor=ACTOR, full_name="Bo", email="bo@example.com")
    with pytest.raises(ValidationError, match="belongs to owner"):
        complaint(store, clinic, owner_id=other["id"])
    with pytest.raises(ValidationError, match="belongs to owner"):
        survey(store, clinic, owner_id=other["id"], animal_id=clinic["animal_id"])


def test_complaint_lifecycle_and_closed_immutable(store: Store, clinic: dict[str, int]) -> None:
    complaint(store, clinic)
    assigned = assign_complaint(
        store, actor=ACTOR, complaint_id=1, assigned_to=clinic["veterinarian_id"]
    )
    assert assigned["assigned_name"] == "Grace Hopper"
    assert [c["id"] for c in list_complaints(store, assigned_to=clinic["veterinarian_id"])] == [1]
    acked = acknowledge_complaint(store, actor=ACTOR, complaint_id=1, at="2026-06-02T09:00:00Z")
    assert acked["status"] == "acknowledged"
    assert acked["acknowledged_at"] == "2026-06-02T09:00:00Z"
    with pytest.raises(InvalidStateError, match="cannot become acknowledged"):
        acknowledge_complaint(store, actor=ACTOR, complaint_id=1)
    investigating = investigate_complaint(store, actor=ACTOR, complaint_id=1)
    assert investigating["status"] == "investigating"
    escalated = escalate_complaint(
        store,
        actor=ACTOR,
        complaint_id=1,
        reason="client asked for a manager",
        at="2026-06-05T09:00:00Z",
    )
    assert escalated["status"] == "escalated"
    assert escalated["escalated_at"] == "2026-06-05T09:00:00Z"
    responded = respond_complaint(
        store,
        actor="manager",
        complaint_id=1,
        resolution="Apologised and explained the delay",
        at="2026-06-10T09:00:00Z",
    )
    assert responded["status"] == "responded"
    assert responded["responded_at"] == "2026-06-10T09:00:00Z"
    # A rejected response escalates again and can be re-responded.
    escalate_complaint(store, actor=ACTOR, complaint_id=1, at="2026-06-11T09:00:00Z")
    respond_complaint(
        store,
        actor="manager",
        complaint_id=1,
        resolution="Full refund agreed",
        at="2026-06-12T09:00:00Z",
    )
    closed = close_complaint(store, actor="manager", complaint_id=1, goodwill="25.00")
    assert closed["status"] == "closed" and closed["goodwill"] == "25.00"
    assert closed["resolution"] == "Full refund agreed"
    # Closed is immutable for every verb.
    for verb in (
        lambda: assign_complaint(
            store, actor=ACTOR, complaint_id=1, assigned_to=clinic["nurse_id"]
        ),
        lambda: acknowledge_complaint(store, actor=ACTOR, complaint_id=1),
        lambda: investigate_complaint(store, actor=ACTOR, complaint_id=1),
        lambda: escalate_complaint(store, actor=ACTOR, complaint_id=1),
        lambda: respond_complaint(store, actor="manager", complaint_id=1, resolution="again"),
        lambda: close_complaint(store, actor="manager", complaint_id=1),
    ):
        with pytest.raises(InvalidStateError):
            verb()


def test_complaint_direct_response_and_stamp_guards(store: Store, clinic: dict[str, int]) -> None:
    complaint(store, clinic)
    with pytest.raises(ValidationError, match="before the complaint was received"):
        acknowledge_complaint(store, actor=ACTOR, complaint_id=1, at="2026-05-01T09:00:00Z")
    with pytest.raises(ValidationError, match="future"):
        escalate_complaint(store, actor=ACTOR, complaint_id=1, at="2999-01-01T00:00:00Z")
    with pytest.raises(ValidationError, match="resolution"):
        respond_complaint(store, actor="manager", complaint_id=1, resolution=" ")
    with pytest.raises(InvalidStateError, match="cannot become closed"):
        close_complaint(store, actor="manager", complaint_id=1)
    # Responding straight from received stamps the acknowledgement.
    responded = respond_complaint(
        store,
        actor="manager",
        complaint_id=1,
        resolution="Sorted on the spot",
        at="2026-06-01T12:00:00Z",
    )
    assert responded["acknowledged_at"] == "2026-06-01T12:00:00Z"
    with pytest.raises(ValidationError, match="must not be negative"):
        close_complaint(store, actor="manager", complaint_id=1, goodwill="-5.00")
    with pytest.raises(ValidationError, match="at most"):
        close_complaint(store, actor="manager", complaint_id=1, goodwill="100000.01")
    closed = close_complaint(store, actor="manager", complaint_id=1)
    assert closed["goodwill"] is None
    # Investigating from received also stamps acknowledgement, and
    # an inactive assignee is refused.
    complaint(store, clinic, category="billing")
    investigating = investigate_complaint(
        store, actor=ACTOR, complaint_id=2, at="2026-06-03T09:00:00Z"
    )
    assert investigating["acknowledged_at"] == "2026-06-03T09:00:00Z"
    former = create_inactive_veterinarian(store)
    with pytest.raises(InvalidStateError, match="inactive"):
        assign_complaint(store, actor=ACTOR, complaint_id=2, assigned_to=former["id"])
    with pytest.raises(InvalidStateError, match="inactive"):
        complaint(store, clinic, assigned_to=former["id"])


def test_complaint_sla_ageing_lists(store: Store, clinic: dict[str, int]) -> None:
    complaint(store, clinic)
    complaint(store, clinic, category="billing", received_at="2026-06-10T10:00:00Z")
    # Due Wednesday 2026-06-03; on the due date itself not overdue.
    assert acknowledgement_overdue(store, as_of="2026-06-03") == []
    overdue = acknowledgement_overdue(store, as_of="2026-06-04")
    assert [(c["id"], c["days_overdue"]) for c in overdue] == [(1, 1)]
    assert set(overdue[0]) == set(OverdueComplaint.__annotations__)
    assert response_overdue(store, as_of="2026-06-15") == []
    late = response_overdue(store, as_of="2026-06-25")
    assert [(c["id"], c["days_overdue"]) for c in late] == [(1, 10), (2, 1)]
    # Acknowledging clears the first list, not the response list.
    acknowledge_complaint(store, actor=ACTOR, complaint_id=1, at="2026-06-04T09:00:00Z")
    assert [c["id"] for c in acknowledgement_overdue(store, as_of="2026-06-25")] == [2]
    assert [c["id"] for c in response_overdue(store, as_of="2026-06-25")] == [1, 2]
    escalate_complaint(store, actor=ACTOR, complaint_id=1, at="2026-06-20T09:00:00Z")
    ageing = escalated_ageing(store, as_of="2026-06-25")
    assert [(c["id"], c["days_escalated"]) for c in ageing] == [(1, 5)]
    assert set(ageing[0]) == set(EscalatedComplaint.__annotations__)
    assert escalated_ageing(store, branch="MAIN", as_of="2026-06-25")[0]["id"] == 1
    with pytest.raises(ValidationError, match="limit must be positive"):
        acknowledgement_overdue(store, limit=0)


def test_repeat_complaint_clients(store: Store, clinic: dict[str, int]) -> None:
    complaint(store, clinic)
    complaint(store, clinic, category="billing", received_at="2026-06-05T10:00:00Z")
    third = complaint(store, clinic, category="communication", received_at="2026-06-20T10:00:00Z")
    assert third["owner_complaint_count"] == 3 and third["repeat_client"] is True
    assert get_complaint(store, 1)["repeat_client"] is True
    repeat = repeat_complaint_clients(store)
    assert set(repeat[0]) == set(RepeatComplaintClient.__annotations__)
    assert repeat[0]["complaints"] == 3 and repeat[0]["open_complaints"] == 3
    assert repeat[0]["latest_received_at"] == "2026-06-20T10:00:00Z"
    assert repeat_complaint_clients(store, min_count=4) == []
    # A period scopes the count: June's first fortnight holds two.
    windowed = repeat_complaint_clients(
        store, min_count=2, from_date="2026-06-01", to_date="2026-06-14"
    )
    assert windowed[0]["complaints"] == 2
    assert repeat_complaint_clients(store, branch="MAIN")[0]["owner_id"] == 1
    with pytest.raises(ValidationError, match="min count"):
        repeat_complaint_clients(store, min_count=0)
    with pytest.raises(ValidationError, match="both --from and --to"):
        repeat_complaint_clients(store, from_date="2026-06-01")


def test_complaint_summaries_zero_rows(store: Store, clinic: dict[str, int]) -> None:
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    complaint(store, clinic)
    respond_complaint(
        store, actor="manager", complaint_id=1, resolution="Apologised", at="2026-06-05T09:00:00Z"
    )
    close_complaint(store, actor="manager", complaint_id=1, goodwill="10.00")
    complaint(store, clinic, category="billing", branch="NORTH")
    branches = branch_complaint_summary(store, as_of="2026-06-20")
    assert [row["branch_code"] for row in branches] == ["MAIN", "NORTH"]
    assert set(branches[0]) == set(BranchComplaintSummary.__annotations__)
    main, north = branches
    assert main["complaints"] == 1 and main["closed"] == 1
    assert main["open_complaints"] == 0 and main["goodwill"] == "10.00"
    assert north["received"] == 1 and north["acknowledgement_overdue"] == 1
    assert north["response_overdue"] == 1
    # A period before any complaint zeroes every branch.
    empty = branch_complaint_summary(
        store, as_of="2026-06-20", from_date="2026-01-01", to_date="2026-01-31"
    )
    assert all(row["complaints"] == 0 for row in empty)
    categories = category_complaint_summary(store)
    assert [row["category"] for row in categories] == [
        "clinical",
        "billing",
        "communication",
        "facilities",
        "other",
    ]
    assert set(categories[0]) == set(CategoryComplaintSummary.__annotations__)
    assert categories[0]["closed"] == 1 and categories[0]["goodwill"] == "10.00"
    assert categories[1]["open_complaints"] == 1
    assert categories[4]["complaints"] == 0
    north_only = category_complaint_summary(store, branch="NORTH")
    assert north_only[0]["complaints"] == 0 and north_only[1]["complaints"] == 1
    severities = severity_complaint_summary(store)
    assert [row["severity"] for row in severities] == list(SEVERITIES)
    assert set(severities[0]) == set(SeverityComplaintSummary.__annotations__)
    assert severities[1]["complaints"] == 2 and severities[1]["closed"] == 1
    assert severities[3]["complaints"] == 0
    sla = complaint_sla_summary(store)
    assert set(sla[0]) == set(BranchComplaintSla.__annotations__)
    main_sla = next(row for row in sla if row["branch_code"] == "MAIN")
    assert main_sla["complaints"] == 1 and main_sla["acknowledged"] == 1
    # Direct response on day four stamps acknowledgement late.
    assert main_sla["acknowledged_within_sla"] == 0
    assert main_sla["acknowledgement_sla_pct"] == 0.0
    assert main_sla["avg_acknowledgement_hours"] == 95.0
    assert main_sla["responded"] == 1 and main_sla["response_sla_pct"] == 100.0
    assert main_sla["avg_response_days"] == 4.0
    assert main_sla["escalation_pct"] == 0.0 and main_sla["closed"] == 1
    assert main_sla["avg_goodwill_cents_per_closed"] == 1000
    north_sla = next(row for row in sla if row["branch_code"] == "NORTH")
    assert north_sla["acknowledgement_sla_pct"] is None
    assert north_sla["avg_response_days"] is None
    assert north_sla["avg_goodwill_cents_per_closed"] is None


def test_feedback_record_list_and_summaries(store: Store, clinic: dict[str, int]) -> None:
    row = survey(
        store,
        clinic,
        animal_id=clinic["animal_id"],
        nps_score=10,
        source="email",
        visit_reference="visit:1",
        comment="Lovely team",
    )
    assert set(row) == set(FeedbackSurvey.__annotations__)
    assert row["rating"] == 5 and row["nps_score"] == 10
    survey(store, clinic, rating=2, nps_score=3, submitted_at="2026-06-16T12:00:00Z")
    survey(store, clinic, rating=4, nps_score=8, submitted_at="2026-06-17T12:00:00Z")
    survey(store, clinic, rating=3, submitted_at="2026-06-18T12:00:00Z")
    assert [f["id"] for f in list_feedback(store)] == [4, 3, 2, 1]
    assert [f["id"] for f in list_feedback(store, min_rating=4)] == [3, 1]
    assert [f["id"] for f in list_feedback(store, source="email")] == [1]
    assert [f["id"] for f in list_feedback(store, owner_id=1, animal_id=1)] == [1]
    windowed = list_feedback(store, from_date="2026-06-16", to_date="2026-06-17")
    assert [f["id"] for f in windowed] == [3, 2]
    assert get_feedback(store, 1)["comment"] == "Lovely team"
    with pytest.raises(NotFoundError, match="feedback survey 99"):
        get_feedback(store, 99)
    branches = branch_feedback_summary(store)
    assert set(branches[0]) == set(BranchFeedbackSummary.__annotations__)
    main = branches[0]
    assert main["surveys"] == 4 and main["average_rating"] == 3.5
    assert (main["promoters"], main["passives"], main["detractors"]) == (1, 1, 1)
    assert main["nps_responses"] == 3 and main["nps"] == 0
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    quiet = branch_feedback_summary(store)[1]
    assert quiet["surveys"] == 0 and quiet["average_rating"] is None
    assert quiet["nps"] is None and quiet["nps_responses"] == 0
    sources = source_feedback_summary(store)
    assert set(sources[0]) == set(SourceFeedbackSummary.__annotations__)
    by_source = {row["source"]: row for row in sources}
    assert by_source["email"]["nps"] == 100
    assert by_source["in_clinic"]["surveys"] == 3
    assert by_source["sms"]["nps"] is None
    # Period and branch scoping on both summaries.
    june = branch_feedback_summary(store, from_date="2026-06-16", to_date="2026-06-30")
    assert june[0]["surveys"] == 3 and june[0]["nps"] == -50
    north = source_feedback_summary(store, branch="NORTH")
    assert all(row["surveys"] == 0 for row in north)
    # Detractors: the rating-2/NPS-3 survey only; rating 3 with no
    # NPS score does not qualify, and neither does a passive.
    unhappy = detractor_feedback(store)
    assert [f["id"] for f in unhappy] == [2]
    assert detractor_feedback(store, branch="NORTH") == []
    assert [
        f["id"] for f in detractor_feedback(store, from_date="2026-06-16", to_date="2026-06-16")
    ] == [2]
    spread = branch_feedback_distribution(store)
    assert set(spread[0]) == set(BranchFeedbackDistribution.__annotations__)
    main_spread = next(row for row in spread if row["branch_code"] == "MAIN")
    assert main_spread["surveys"] == 4
    assert (main_spread["rating_2"], main_spread["rating_3"]) == (1, 1)
    assert (main_spread["rating_4"], main_spread["rating_5"]) == (1, 1)
    assert main_spread["unhappy_pct"] == 25.0
    assert main_spread["delighted_pct"] == 25.0
    assert (main_spread["promoters"], main_spread["passives"]) == (1, 1)
    assert (main_spread["detractors"], main_spread["unscored"]) == (1, 1)
    north_spread = next(row for row in spread if row["branch_code"] == "NORTH")
    assert north_spread["surveys"] == 0 and north_spread["unhappy_pct"] is None


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"rating": 0}, "rating must be between"),
        ({"rating": 6}, "rating must be between"),
        ({"rating": True}, "rating must be between"),
        ({"nps_score": -1}, "nps score"),
        ({"nps_score": 11}, "nps score"),
        ({"source": "carrier_pigeon"}, "source must be one of"),
        ({"submitted_at": "2999-01-01T00:00:00Z"}, "future"),
        ({"owner_id": 99}, "owner 99"),
    ],
)
def test_feedback_validation(
    store: Store, clinic: dict[str, int], overrides: dict[str, object], match: str
) -> None:
    with pytest.raises((ValidationError, NotFoundError), match=match):
        survey(store, clinic, **overrides)
    with pytest.raises(ValidationError, match="min rating"):
        list_feedback(store, min_rating=9)
    with pytest.raises(ValidationError, match="source must be one of"):
        list_feedback(store, source="bogus")


def test_second_animal_complaints_stay_with_owner(store: Store, clinic: dict[str, int]) -> None:
    other = create_second_animal(store, clinic)
    row = complaint(store, clinic, animal_id=other["id"])
    assert row["animal_name"] == "Miso"
    assert [c["id"] for c in list_complaints(store, animal_id=other["id"])] == [1]


def test_complaint_assignee_workload(store: Store, clinic: dict[str, int]) -> None:
    complaint(store, clinic, assigned_to=clinic["veterinarian_id"])
    complaint(
        store,
        clinic,
        category="billing",
        assigned_to=clinic["veterinarian_id"],
        received_at="2026-06-10T10:00:00Z",
    )
    respond_complaint(
        store, actor="manager", complaint_id=2, resolution="Refunded", at="2026-06-12T10:00:00Z"
    )
    close_complaint(store, actor="manager", complaint_id=2, goodwill="40.00")
    complaint(store, clinic, category="facilities", assigned_to=clinic["nurse_id"])
    escalate_complaint(store, actor=ACTOR, complaint_id=3, at="2026-06-04T09:00:00Z")
    complaint(store, clinic, category="other")  # unassigned: no row
    load = complaint_assignee_workload(store, as_of="2026-06-20")
    assert set(load[0]) == set(ComplaintAssigneeWorkload.__annotations__)
    # Equal open and overdue counts fall back to name order.
    assert [row["staff_name"] for row in load] == ["Alan Turing", "Grace Hopper"]
    by_staff = {row["staff_id"]: row for row in load}
    vet = by_staff[clinic["veterinarian_id"]]
    assert vet["assigned"] == 2 and vet["open_complaints"] == 1
    assert vet["acknowledgement_overdue"] == 1 and vet["response_overdue"] == 1
    assert vet["closed"] == 1 and vet["goodwill"] == "40.00"
    assert vet["oldest_open_received_at"] == RECEIVED
    assert vet["avg_response_days"] == 2.0
    nurse = by_staff[clinic["nurse_id"]]
    assert nurse["escalated"] == 1 and nurse["avg_response_days"] is None
    assert complaint_assignee_workload(store, branch="MAIN", as_of="2026-06-20") == load
