"""Home visits: scheduling, lifecycle, outcome, workload, CLI."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from conftest import (
    ACTOR,
    assert_export_only,
    book_clinic_appointment,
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
from vetora.home_visit_lifecycle import transition_home_visit
from vetora.home_visit_reporting import branch_workload, staff_workload
from vetora.home_visits import (
    get_home_visit,
    list_home_visits,
    overdue_follow_ups,
    schedule_home_visit,
    upcoming_home_visits,
)
from vetora.registry import create_animal, create_owner
from vetora.results_home_visits import (
    BranchWorkload,
    HomeVisit,
    OverdueFollowUp,
    StaffWorkload,
)
from vetora.store import Store


def visit(store: Store, clinic: dict[str, int], **kw: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "staff_id": clinic["veterinarian_id"],
        "scheduled_start": "2026-05-01T10:00:00Z",
        "scheduled_end": "2026-05-01T11:00:00Z",
        "reason": "wound check",
        "visit_address": "1 Rose Lane",
        **kw,
    }
    return dict(schedule_home_visit(store, **values))


def move(store: Store, visit_id: int, status: str, **kw: Any) -> dict[str, Any]:
    return dict(
        transition_home_visit(store, actor=ACTOR, visit_id=visit_id, new_status=status, **kw)
    )


def complete(store: Store, clinic: dict[str, int], **kw: Any) -> dict[str, Any]:
    """One visit taken through depart/arrive/complete on 2026-05-01."""
    booked = visit(store, clinic, **kw)
    move(store, booked["id"], "en_route", at="2026-05-01T09:40:00Z")
    move(store, booked["id"], "in_progress", at="2026-05-01T10:05:00Z")
    return move(
        store,
        booked["id"],
        "completed",
        at="2026-05-01T10:40:00Z",
        findings="wound healing well",
        follow_up_by="2026-05-08",
    )


def test_schedule_derives_client_and_snapshots_address(
    store: Store, clinic: dict[str, int]
) -> None:
    owner = create_owner(
        store, actor=ACTOR, full_name="Bea", email="bea@example.com", address="9 Fern Way"
    )
    animal = create_animal(store, actor=ACTOR, owner_id=owner["id"], name="Pip", species="cat")
    booked = visit(store, clinic, animal_id=animal["id"], visit_address=None)
    assert booked["owner_id"] == owner["id"] and booked["owner_name"] == "Bea"
    assert booked["visit_address"] == "9 Fern Way" and booked["branch_code"] == "MAIN"
    assert booked["status"] == "scheduled" and booked["follow_up_required"] is False
    assert booked["visit_fee"] is None and booked["findings"] is None
    explicit = visit(
        store,
        clinic,
        scheduled_start="2026-05-01T12:00:00Z",
        scheduled_end="2026-05-01T13:00:00Z",
        address_notes="side gate",
        travel_distance_metres=3200,
        travel_minutes=12,
        visit_fee="45.00",
        notes="bring scales",
    )
    assert explicit["visit_fee_cents"] == 4500 and explicit["visit_fee"] == "45.00"
    assert explicit["address_notes"] == "side gate"
    with pytest.raises(ValidationError, match="not the owner"):
        visit(
            store,
            clinic,
            owner_id=owner["id"],
            scheduled_start="2026-05-02T10:00:00Z",
            scheduled_end="2026-05-02T11:00:00Z",
        )
    with pytest.raises(ValidationError, match="no address on file"):
        visit(
            store,
            clinic,
            visit_address=None,
            scheduled_start="2026-05-02T10:00:00Z",
            scheduled_end="2026-05-02T11:00:00Z",
        )
    north = create_branch(store, actor=ACTOR, code="NORTH", name="North")
    dispatched = visit(
        store,
        clinic,
        branch="NORTH",
        scheduled_start="2026-05-03T10:00:00Z",
        scheduled_end="2026-05-03T11:00:00Z",
    )
    assert dispatched["branch_id"] == north["id"]
    create_branch(store, actor=ACTOR, code="SHUT", name="Shut", status="inactive")
    with pytest.raises(InvalidStateError, match="inactive"):
        visit(
            store,
            clinic,
            branch="SHUT",
            scheduled_start="2026-05-04T10:00:00Z",
            scheduled_end="2026-05-04T11:00:00Z",
        )


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"scheduled_end": "2026-05-01T10:00:00Z"}, "must be after"),
        ({"scheduled_end": "2026-05-01T10:10:00Z"}, "between 15 minutes"),
        ({"scheduled_end": "2026-05-01T23:00:00Z"}, "between 15 minutes"),
        ({"scheduled_start": "2026-05-01T10:00:00"}, "timezone"),
        ({"reason": "  "}, "reason"),
        ({"travel_distance_metres": -1}, "travel distance"),
        ({"travel_distance_metres": True}, "travel distance"),
        ({"travel_minutes": 721}, "travel minutes"),
        ({"visit_fee": "-1.00"}, "visit fee"),
        ({"visit_fee": "1.005"}, "visit fee"),
        ({"visit_fee": "100000.01"}, "at most"),
    ],
)
def test_schedule_validation(
    store: Store, clinic: dict[str, int], overrides: dict[str, Any], match: str
) -> None:
    with pytest.raises(ValidationError, match=match):
        visit(store, clinic, **overrides)


def test_schedule_unknown_and_inactive_people(store: Store, clinic: dict[str, int]) -> None:
    with pytest.raises(NotFoundError, match="animal 99"):
        visit(store, clinic, animal_id=99)
    with pytest.raises(NotFoundError, match="staff member 99"):
        visit(store, clinic, staff_id=99)
    inactive = create_inactive_veterinarian(store)
    with pytest.raises(InvalidStateError, match="inactive"):
        visit(store, clinic, staff_id=inactive["id"])


def test_overlap_rules_staff_animal_and_appointments(store: Store, clinic: dict[str, int]) -> None:
    booked = visit(store, clinic)
    other = create_second_animal(store, clinic)
    with pytest.raises(ConflictError, match="staff member is already booked by home visit"):
        visit(
            store,
            clinic,
            animal_id=other["id"],
            scheduled_start="2026-05-01T10:30:00Z",
            scheduled_end="2026-05-01T11:30:00Z",
        )
    with pytest.raises(ConflictError, match="animal is already booked by home visit"):
        visit(
            store,
            clinic,
            staff_id=clinic["nurse_id"],
            scheduled_start="2026-05-01T10:30:00Z",
            scheduled_end="2026-05-01T11:30:00Z",
        )
    adjacent = visit(
        store, clinic, scheduled_start="2026-05-01T11:00:00Z", scheduled_end="2026-05-01T12:00:00Z"
    )
    assert adjacent["status"] == "scheduled"
    move(store, adjacent["id"], "cancelled", at="2026-05-01T09:00:00Z", reason="rescheduled")
    freed = visit(
        store, clinic, scheduled_start="2026-05-01T11:00:00Z", scheduled_end="2026-05-01T12:00:00Z"
    )
    assert freed["id"] != adjacent["id"]
    # The shared rule runs both ways against in-clinic appointments.
    with pytest.raises(ConflictError, match="home visit"):
        book_clinic_appointment(store, clinic, starts_at="2026-05-01T10:30:00Z")
    book_clinic_appointment(store, clinic, starts_at="2026-05-02T10:00:00Z")
    with pytest.raises(ConflictError, match="appointment"):
        visit(
            store,
            clinic,
            scheduled_start="2026-05-02T10:15:00Z",
            scheduled_end="2026-05-02T11:15:00Z",
        )
    assert get_home_visit(store, booked["id"])["id"] == booked["id"]


def test_lifecycle_happy_path_and_outcome(store: Store, clinic: dict[str, int]) -> None:
    done = complete(store, clinic, travel_distance_metres=3200, travel_minutes=12)
    assert done["status"] == "completed" and done["departed_at"] == "2026-05-01T09:40:00Z"
    assert done["arrived_at"] == "2026-05-01T10:05:00Z"
    assert done["completed_at"] == "2026-05-01T10:40:00Z"
    assert done["findings"] == "wound healing well" and done["follow_up_required"] is True
    assert done["follow_up_by"] == "2026-05-08"
    assert done["outcome_recorded_by"] == clinic["veterinarian_id"]
    assert done["outcome_recorded_by_name"] == "Grace Hopper"
    actions = [
        row[0]
        for row in store.connection.execute(
            "SELECT action FROM audit_log WHERE entity = 'home_visit' ORDER BY id"
        )
    ]
    assert actions == ["schedule", "status", "status", "status"]
    # A completed visit keeps its window.
    with pytest.raises(ConflictError, match="home visit"):
        visit(
            store,
            clinic,
            scheduled_start="2026-05-01T10:30:00Z",
            scheduled_end="2026-05-01T11:30:00Z",
        )


def test_transition_guards(store: Store, clinic: dict[str, int]) -> None:
    booked = visit(store, clinic)
    with pytest.raises(InvalidStateError, match="cannot become completed"):
        move(store, booked["id"], "completed", findings="done", at="2026-05-01T10:30:00Z")
    with pytest.raises(InvalidStateError, match="cannot depart"):
        move(store, booked["id"], "en_route", at="2026-05-01T11:00:00Z")
    with pytest.raises(InvalidStateError, match="no-show before"):
        move(store, booked["id"], "no_show", at="2026-05-01T09:00:00Z", reason="nobody home")
    with pytest.raises(ValidationError, match="requires a reason"):
        move(store, booked["id"], "cancelled", at="2026-05-01T09:00:00Z")
    with pytest.raises(ValidationError, match="cancel or no-show only"):
        move(store, booked["id"], "en_route", at="2026-05-01T09:40:00Z", reason="traffic")
    with pytest.raises(ValidationError, match="completion only"):
        move(
            store,
            booked["id"],
            "cancelled",
            at="2026-05-01T09:00:00Z",
            reason="rescheduled",
            findings="seen anyway",
        )
    move(store, booked["id"], "en_route", at="2026-05-01T09:40:00Z")
    with pytest.raises(InvalidStateError, match="predate departure"):
        move(store, booked["id"], "in_progress", at="2026-05-01T09:30:00Z")
    move(store, booked["id"], "in_progress", at="2026-05-01T09:55:00Z")
    with pytest.raises(ValidationError, match="requires findings"):
        move(store, booked["id"], "completed", at="2026-05-01T10:30:00Z")
    with pytest.raises(InvalidStateError, match="cannot complete before"):
        move(store, booked["id"], "completed", at="2026-05-01T09:58:00Z", findings="early")
    with pytest.raises(ValidationError, match="follow up by"):
        move(
            store,
            booked["id"],
            "completed",
            at="2026-05-01T10:30:00Z",
            findings="done",
            follow_up_by="2026-04-30",
        )
    aborted = move(
        store, booked["id"], "cancelled", at="2026-05-01T10:20:00Z", reason="animal too distressed"
    )
    assert aborted["status_reason"] == "animal too distressed"
    with pytest.raises(InvalidStateError, match="final"):
        move(store, booked["id"], "en_route", at="2026-05-01T10:25:00Z")


def test_no_show_and_late_cancel_guards(store: Store, clinic: dict[str, int]) -> None:
    booked = visit(store, clinic)
    with pytest.raises(InvalidStateError, match="mark it no-show instead"):
        move(store, booked["id"], "cancelled", at="2026-05-01T11:00:00Z", reason="too late")
    shown = move(store, booked["id"], "no_show", at="2026-05-01T10:15:00Z", reason="nobody home")
    assert shown["status"] == "no_show"
    with pytest.raises(InvalidStateError, match="final"):
        move(store, booked["id"], "in_progress", at="2026-05-01T10:20:00Z")
    # The freed window can be rebooked.
    assert visit(store, clinic)["status"] == "scheduled"
    with pytest.raises(NotFoundError, match="home visit 99"):
        move(store, 99, "en_route")
    with pytest.raises(ValidationError, match="status"):
        move(store, booked["id"], "teleported")


def test_list_upcoming_and_follow_up_overdue(store: Store, clinic: dict[str, int]) -> None:
    done = complete(store, clinic)
    later = visit(
        store, clinic, scheduled_start="2026-05-03T10:00:00Z", scheduled_end="2026-05-03T11:00:00Z"
    )
    visit(
        store,
        clinic,
        staff_id=clinic["nurse_id"],
        scheduled_start="2026-05-20T10:00:00Z",
        scheduled_end="2026-05-20T11:00:00Z",
    )
    assert [row["id"] for row in list_home_visits(store)] == [done["id"], later["id"], 3]
    assert [row["id"] for row in list_home_visits(store, status="completed")] == [done["id"]]
    assert len(list_home_visits(store, staff_id=clinic["nurse_id"])) == 1
    assert len(list_home_visits(store, branch="MAIN")) == 3
    assert len(list_home_visits(store, animal_id=clinic["animal_id"], limit=2)) == 2
    with pytest.raises(ValidationError, match="limit"):
        list_home_visits(store, limit=0)
    with pytest.raises(ValidationError, match="status"):
        list_home_visits(store, status="pending")
    upcoming = upcoming_home_visits(store, as_of="2026-05-02T09:00:00Z", days=7)
    assert [row["id"] for row in upcoming] == [later["id"]]
    move(store, later["id"], "en_route", at="2026-05-03T09:40:00Z")
    assert [
        row["id"] for row in upcoming_home_visits(store, as_of="2026-05-03T10:30:00Z", days=1)
    ] == [later["id"]]
    with pytest.raises(ValidationError, match="days"):
        upcoming_home_visits(store, days=0)
    assert overdue_follow_ups(store, as_of="2026-05-07") == []
    overdue = overdue_follow_ups(store, as_of="2026-05-10")
    assert [row["id"] for row in overdue] == [done["id"]]
    assert overdue[0]["days_overdue"] == 2
    with pytest.raises(ValidationError, match="limit"):
        overdue_follow_ups(store, limit=0)


def test_workload_summaries(store: Store, clinic: dict[str, int]) -> None:
    complete(store, clinic, travel_distance_metres=3200, travel_minutes=12, visit_fee="45.00")
    cancelled = visit(
        store,
        clinic,
        scheduled_start="2026-05-02T10:00:00Z",
        scheduled_end="2026-05-02T11:00:00Z",
        visit_fee="30.00",
    )
    move(store, cancelled["id"], "cancelled", at="2026-05-01T12:00:00Z", reason="rescheduled")
    create_branch(store, actor=ACTOR, code="NORTH", name="North")
    staff = {row["staff_id"]: row for row in staff_workload(store)}
    vet = staff[clinic["veterinarian_id"]]
    assert vet["visits"] == 2 and vet["completed"] == 1 and vet["cancelled"] == 1
    assert vet["travel_distance_metres"] == 3200 and vet["visit_fees"] == "75.00"
    assert staff[clinic["nurse_id"]]["visits"] == 0
    may = staff_workload(store, from_date="2026-05-01", to_date="2026-05-01")
    assert {row["staff_id"]: row["visits"] for row in may}[clinic["veterinarian_id"]] == 1
    branches = {row["branch_code"]: row for row in branch_workload(store)}
    assert branches["MAIN"]["visits"] == 2 and branches["NORTH"]["visits"] == 0
    assert branches["NORTH"]["visit_fees"] == "0.00"
    with pytest.raises(ValidationError, match="both --from and --to"):
        staff_workload(store, from_date="2026-05-01")
    with pytest.raises(ValidationError, match="both --from and --to"):
        branch_workload(store, to_date="2026-05-01")


def test_result_key_pins(store: Store, clinic: dict[str, int]) -> None:
    done = complete(store, clinic)
    assert set(done) == set(HomeVisit.__annotations__)
    assert set(overdue_follow_ups(store, as_of="2026-05-09")[0]) == set(
        OverdueFollowUp.__annotations__
    )
    assert set(staff_workload(store)[0]) == set(StaffWorkload.__annotations__)
    assert set(branch_workload(store)[0]) == set(BranchWorkload.__annotations__)


def test_branch_deactivation_blocked_by_future_visit(store: Store, clinic: dict[str, int]) -> None:
    create_branch(store, actor=ACTOR, code="NORTH", name="North")
    visit(
        store,
        clinic,
        branch="NORTH",
        scheduled_start="2999-01-01T10:00:00Z",
        scheduled_end="2999-01-01T11:00:00Z",
    )
    with pytest.raises(InvalidStateError, match="future home visit"):
        deactivate_branch(store, actor=ACTOR, ref="NORTH")


def test_cli_home_visit_flow(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    seed_cli_clinic(db)
    ok_cli_as(
        db,
        ACTOR,
        "home-visit",
        "add",
        "--animal-id",
        "1",
        "--staff-id",
        "1",
        "--scheduled-start",
        "2026-05-01T10:00:00Z",
        "--scheduled-end",
        "2026-05-01T11:00:00Z",
        "--reason",
        "wound check",
        "--address",
        "1 Rose Lane",
        "--visit-fee",
        "45.00",
    )
    code, err = err_cli_as(
        db,
        ACTOR,
        capsys,
        "home-visit",
        "add",
        "--animal-id",
        "1",
        "--staff-id",
        "1",
        "--scheduled-start",
        "2026-05-01T10:30:00Z",
        "--scheduled-end",
        "2026-05-01T11:30:00Z",
        "--reason",
        "clash",
        "--address",
        "1 Rose Lane",
    )
    assert code == 1 and "conflict" in err
    code, _err = err_cli_as(
        db,
        ACTOR,
        capsys,
        "home-visit",
        "add",
        "--animal-id",
        "1",
        "--staff-id",
        "1",
        "--scheduled-start",
        "2026-05-02T10:00:00Z",
        "--scheduled-end",
        "2026-05-02T10:05:00Z",
        "--reason",
        "short",
        "--address",
        "1 Rose Lane",
    )
    assert code == 2
    code, _err = err_cli_as(db, ACTOR, capsys, "home-visit", "show", "99")
    assert code == 1
    upcoming = ok_json_as(
        db, ACTOR, capsys, "home-visit", "upcoming", "--as-of", "2026-05-01T09:00:00Z"
    )
    assert [row["id"] for row in upcoming] == [1]  # type: ignore[union-attr]
    ok_cli_as(db, ACTOR, "home-visit", "depart", "1", "--at", "2026-05-01T09:40:00Z")
    ok_cli_as(db, ACTOR, "home-visit", "arrive", "1", "--at", "2026-05-01T10:05:00Z")
    ok_cli_as(
        db,
        ACTOR,
        "home-visit",
        "complete",
        "1",
        "--findings",
        "healing",
        "--follow-up-by",
        "2026-05-08",
        "--at",
        "2026-05-01T10:40:00Z",
    )
    shown = ok_json_as(db, ACTOR, capsys, "home-visit", "show", "1")
    assert shown["status"] == "completed" and shown["findings"] == "healing"  # type: ignore[index]
    overdue = ok_json_as(
        db, ACTOR, capsys, "home-visit", "follow-up-overdue", "--as-of", "2026-05-09"
    )
    assert overdue[0]["days_overdue"] == 1  # type: ignore[index]
    listed = ok_json_as(db, ACTOR, capsys, "home-visit", "list", "--status", "completed")
    assert len(listed) == 1  # type: ignore[arg-type]
    staff = ok_json_as(db, ACTOR, capsys, "home-visit", "staff-workload")
    assert staff[0]["completed"] == 1  # type: ignore[index]
    branches = ok_json_as(
        db,
        ACTOR,
        capsys,
        "home-visit",
        "branch-workload",
        "--from",
        "2026-05-01",
        "--to",
        "2026-05-31",
    )
    assert branches[0]["branch_code"] == "MAIN"  # type: ignore[index]


def test_export_health_and_migration_33(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    complete(store, clinic)
    assert store.schema_version == 33
    health = health_report(store)
    assert health["status"] == "ok"
    assert health["counts"]["home_visits"] == 1
    assert health["counts"]["home_visit_outcomes"] == 1
    assert_export_only(store, tmp_path, ("home_visits", "home_visit_outcomes"))
    path = tmp_path / "old.db"
    seed_legacy_owner(database_at_schema(path, 32))
    with Store(path) as upgraded:
        assert upgraded.schema_version == 33
        assert {"home_visits", "home_visit_outcomes"} <= table_names(upgraded)
        assert (
            upgraded.connection.execute("SELECT full_name FROM owners WHERE id = 1").fetchone()[0]
            == "Ada"
        )
