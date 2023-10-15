"""Staff rotas: working-time rules, publish workflow and enforcement.

Seeded through domain creators; the upgrade test seeds raw rows because
it simulates a database written by the previous release (schema 15),
before rota tables existed.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from tests.conftest import ACTOR, STAFF_ADD

from vetora.branches import create_branch, deactivate_branch, get_branch_by_code
from vetora.cli import main
from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from vetora.health import health_report
from vetora.migrations import MIGRATIONS
from vetora.registry import create_room, create_staff
from vetora.rota import (
    list_weeks,
    publish_week,
    require_rota_coverage,
    set_rota_enforcement,
    week_start_for,
)
from vetora.rota_report import coverage_report, staff_hours_report
from vetora.rota_shifts import (
    cancel_shift,
    complete_shift,
    create_shift,
    get_shift,
    list_shifts,
    update_shift,
)
from vetora.rota_swaps import (
    cancel_swap,
    decide_swap,
    get_swap,
    list_swaps,
    request_swap,
    respond_swap,
)
from vetora.scheduling import book_appointment, change_status, reschedule_appointment
from vetora.store import Store
from vetora.transfer import export_entity, export_snapshot
from vetora.validation import parse_instant
from vetora.waitlist import add_waitlist_entry, promote_waitlist_entry


def add(
    store: Store,
    staff_id: int,
    starts_at: str,
    ends_at: str,
    branch: str | None = None,
) -> dict[str, Any]:
    return create_shift(
        store, actor=ACTOR, staff_id=staff_id, starts_at=starts_at, ends_at=ends_at, branch=branch
    )


def test_cross_branch_shift_publish_lock_and_completion(
    store: Store, clinic: dict[str, int]
) -> None:
    create_branch(store, actor=ACTOR, code="NORTH", name="North site")
    shift = add(
        store, clinic["veterinarian_id"], "2026-01-05T08:00:00Z", "2026-01-05T16:00:00Z", "NORTH"
    )
    # The point of a rota: the shift branch differs from the home branch.
    assert shift["branch_code"] == "NORTH" and shift["home_branch_code"] == "MAIN"
    assert shift["status"] == "planned" and shift["role_on_shift"] == "veterinarian"
    weeks = list_weeks(store, branch="NORTH")
    assert [(w["week_start"], w["status"], w["shifts"]) for w in weeks] == [
        ("2026-01-05", "draft", 1)
    ]
    # Publishing by any day of the week normalises to its Monday.
    published = publish_week(store, actor="manager", branch="NORTH", week_start="2026-01-07")
    assert published["status"] == "published" and published["shifts_published"] == 1
    assert get_shift(store, int(shift["id"]))["status"] == "published"
    with pytest.raises(InvalidStateError, match="only planned shifts can move"):
        update_shift(
            store,
            actor=ACTOR,
            shift_id=int(shift["id"]),
            starts_at="2026-01-06T08:00:00Z",
            ends_at="2026-01-06T16:00:00Z",
        )
    # Cover added to a published week is published immediately, not draft.
    cover = add(store, clinic["nurse_id"], "2026-01-05T08:00:00Z", "2026-01-05T16:00:00Z", "NORTH")
    assert cover["status"] == "published"
    done = complete_shift(store, actor=ACTOR, shift_id=int(shift["id"]))
    assert done["status"] == "completed"
    with pytest.raises(InvalidStateError, match="already published"):
        publish_week(store, actor="manager", branch="NORTH", week_start="2026-01-05")
    with pytest.raises(NotFoundError, match="no rota week"):
        publish_week(store, actor="manager", branch="NORTH", week_start="2026-02-02")


def test_overlap_and_rest_boundaries_are_exact(store: Store, clinic: dict[str, int]) -> None:
    vet = clinic["veterinarian_id"]
    add(store, vet, "2026-01-05T08:00:00Z", "2026-01-05T16:00:00Z")
    with pytest.raises(ConflictError, match="already has shift"):
        add(store, vet, "2026-01-05T15:59:00Z", "2026-01-05T20:00:00Z")
    # 10h59m of rest refuses; exactly 11h is allowed.
    with pytest.raises(ConflictError, match="659 minutes of rest"):
        add(store, vet, "2026-01-06T02:59:00Z", "2026-01-06T06:00:00Z")
    night = add(store, vet, "2026-01-06T03:00:00Z", "2026-01-06T06:00:00Z")
    assert night["status"] == "planned"
    # The rest rule also binds backwards, before an existing shift.
    with pytest.raises(ConflictError, match="minutes of rest"):
        add(store, vet, "2026-01-04T18:00:00Z", "2026-01-04T21:01:00Z")
    early = add(store, vet, "2026-01-04T18:00:00Z", "2026-01-04T21:00:00Z")
    assert early["ends_at"] == "2026-01-04T21:00:00Z"
    # A different person may work the identical hours.
    other = add(store, clinic["nurse_id"], "2026-01-05T08:00:00Z", "2026-01-05T16:00:00Z")
    assert other["staff_id"] == clinic["nurse_id"]


def test_shift_length_and_weekly_cap_boundaries(store: Store, clinic: dict[str, int]) -> None:
    vet = clinic["veterinarian_id"]
    with pytest.raises(ValidationError, match="between 15 and 960"):
        add(store, vet, "2026-01-05T08:00:00Z", "2026-01-06T00:01:00Z")
    with pytest.raises(ValidationError, match="between 15 and 960"):
        add(store, vet, "2026-01-05T08:00:00Z", "2026-01-05T08:14:00Z")
    with pytest.raises(ValidationError, match="after starts at"):
        add(store, vet, "2026-01-05T08:00:00Z", "2026-01-05T08:00:00Z")
    long_day = add(store, vet, "2026-01-05T00:00:00Z", "2026-01-05T16:00:00Z")
    assert long_day["status"] == "planned"  # exactly 16 hours is allowed
    cancel_shift(store, actor=ACTOR, shift_id=int(long_day["id"]), reason="plan changed")
    for day in range(5, 11):  # Monday to Saturday, 8 hours each: 48 exactly
        add(store, vet, f"2026-01-{day:02d}T08:00:00Z", f"2026-01-{day:02d}T16:00:00Z")
    with pytest.raises(ConflictError, match="would work 2895 minutes.*cap is 2880"):
        add(store, vet, "2026-01-11T08:00:00Z", "2026-01-11T08:15:00Z")
    # Next week is a fresh allowance (rest from Saturday is satisfied).
    monday = add(store, vet, "2026-01-12T08:00:00Z", "2026-01-12T16:00:00Z")
    assert monday["status"] == "planned"


def test_sunday_night_shift_splits_between_weeks(store: Store, clinic: dict[str, int]) -> None:
    vet = clinic["veterinarian_id"]
    for day in range(5, 10):  # 40 hours Monday to Friday
        add(store, vet, f"2026-01-{day:02d}T08:00:00Z", f"2026-01-{day:02d}T16:00:00Z")
    add(store, vet, "2026-01-10T08:00:00Z", "2026-01-10T13:00:00Z")  # 45 in the week
    # Sunday 20:00 to Monday 04:00 puts 4 hours in this week: 49, refused.
    with pytest.raises(ConflictError, match="would work 2940 minutes"):
        add(store, vet, "2026-01-11T20:00:00Z", "2026-01-12T04:00:00Z")
    # Starting an hour later puts exactly 3 hours here (48) and 4 in the next.
    crossing = add(store, vet, "2026-01-11T21:00:00Z", "2026-01-12T04:00:00Z")
    assert crossing["status"] == "planned"


def test_inactive_people_sites_and_role_mismatch_refuse(
    store: Store, clinic: dict[str, int]
) -> None:
    inactive = create_staff(
        store,
        actor=ACTOR,
        full_name="Retired Vet",
        role="veterinarian",
        email="retired@example.com",
        active=False,
    )
    with pytest.raises(InvalidStateError, match="is inactive"):
        add(store, int(inactive["id"]), "2026-01-05T08:00:00Z", "2026-01-05T16:00:00Z")
    create_branch(store, actor=ACTOR, code="EAST", name="East site")
    deactivate_branch(store, actor=ACTOR, ref="EAST")
    with pytest.raises(InvalidStateError, match="branch EAST is inactive"):
        add(
            store, clinic["veterinarian_id"], "2026-01-05T08:00:00Z", "2026-01-05T16:00:00Z", "EAST"
        )
    with pytest.raises(ValidationError, match="cannot be rostered as a veterinarian"):
        create_shift(
            store,
            actor=ACTOR,
            staff_id=clinic["nurse_id"],
            starts_at="2026-01-05T08:00:00Z",
            ends_at="2026-01-05T16:00:00Z",
            role_on_shift="veterinarian",
        )
    with pytest.raises(NotFoundError, match="staff member 999"):
        add(store, 999, "2026-01-05T08:00:00Z", "2026-01-05T16:00:00Z")


def test_cancel_frees_the_person_and_update_revalidates(
    store: Store, clinic: dict[str, int]
) -> None:
    vet = clinic["veterinarian_id"]
    first = add(store, vet, "2026-01-05T08:00:00Z", "2026-01-05T16:00:00Z")
    second = add(store, vet, "2026-01-06T08:00:00Z", "2026-01-06T16:00:00Z")
    with pytest.raises(ConflictError, match="already has shift"):
        update_shift(
            store,
            actor=ACTOR,
            shift_id=int(second["id"]),
            starts_at="2026-01-05T12:00:00Z",
            ends_at="2026-01-05T20:00:00Z",
        )
    moved = update_shift(
        store,
        actor=ACTOR,
        shift_id=int(second["id"]),
        starts_at="2026-01-07T08:00:00Z",
        ends_at="2026-01-07T16:00:00Z",
    )
    assert moved["starts_at"] == "2026-01-07T08:00:00Z"
    with pytest.raises(ValidationError, match="must not be blank"):
        cancel_shift(store, actor=ACTOR, shift_id=int(first["id"]), reason="  ")
    cancelled = cancel_shift(store, actor=ACTOR, shift_id=int(first["id"]), reason="sick")
    assert cancelled["status"] == "cancelled" and cancelled["cancel_reason"] == "sick"
    replacement = add(store, vet, "2026-01-05T08:00:00Z", "2026-01-05T16:00:00Z")
    assert replacement["id"] != first["id"]
    with pytest.raises(InvalidStateError, match="is cancelled and final"):
        cancel_shift(store, actor=ACTOR, shift_id=int(first["id"]), reason="again")
    planned = list_shifts(store, staff_id=vet, status="planned")
    assert [s["starts_at"] for s in planned] == [
        "2026-01-05T08:00:00Z",
        "2026-01-07T08:00:00Z",
    ]
    assert list_shifts(store, from_date="2026-01-07", to_date="2026-01-07")[0]["id"] == second["id"]


def test_enforcement_flag_and_coverage_rule(store: Store, clinic: dict[str, int]) -> None:
    vet = clinic["veterinarian_id"]
    start = parse_instant("2026-01-05T10:00:00Z", field="starts at")
    end = parse_instant("2026-01-05T10:30:00Z", field="ends at")
    assert get_branch_by_code(store, "MAIN")["rota_enforced"] is False
    assert (
        require_rota_coverage(store, veterinarian_id=vet, branch_id=1, start=start, end=end)
        is False
    )
    branch = set_rota_enforcement(store, actor="manager", branch="MAIN", enabled=True)
    assert branch["rota_enforced"] is True
    with pytest.raises(InvalidStateError, match="already on"):
        set_rota_enforcement(store, actor="manager", branch="MAIN", enabled=True)
    with pytest.raises(ConflictError, match="no published shift"):
        require_rota_coverage(store, veterinarian_id=vet, branch_id=1, start=start, end=end)
    add(store, vet, "2026-01-05T08:00:00Z", "2026-01-05T16:00:00Z")
    with pytest.raises(ConflictError, match="no published shift"):
        require_rota_coverage(store, veterinarian_id=vet, branch_id=1, start=start, end=end)
    publish_week(store, actor="manager", branch="MAIN", week_start="2026-01-05")
    assert (
        require_rota_coverage(store, veterinarian_id=vet, branch_id=1, start=start, end=end) is True
    )
    # Covering exactly to the shift's end is fine; one minute past is not.
    edge = parse_instant("2026-01-05T16:00:00Z", field="ends at")
    assert require_rota_coverage(store, veterinarian_id=vet, branch_id=1, start=start, end=edge)
    past = parse_instant("2026-01-05T16:01:00Z", field="ends at")
    with pytest.raises(ConflictError, match="no published shift"):
        require_rota_coverage(store, veterinarian_id=vet, branch_id=1, start=start, end=past)
    set_rota_enforcement(store, actor="manager", branch="MAIN", enabled=False)
    assert get_branch_by_code(store, "MAIN")["rota_enforced"] is False


def test_branch_with_future_shifts_cannot_deactivate(store: Store, clinic: dict[str, int]) -> None:
    create_branch(store, actor=ACTOR, code="WEST", name="West site")
    shift = add(store, clinic["nurse_id"], "2027-01-04T08:00:00Z", "2027-01-04T16:00:00Z", "WEST")
    with pytest.raises(InvalidStateError, match="1 future rota shift"):
        deactivate_branch(store, actor=ACTOR, ref="WEST")
    cancel_shift(store, actor=ACTOR, shift_id=int(shift["id"]), reason="site closing")
    assert deactivate_branch(store, actor=ACTOR, ref="WEST")["status"] == "inactive"


def test_week_start_for_normalises_to_monday() -> None:
    assert week_start_for(date(2026, 1, 11)).isoformat() == "2026-01-05"  # Sunday
    assert week_start_for(date(2026, 1, 12)).isoformat() == "2026-01-12"  # Monday


def test_upgrade_from_schema_15_keeps_live_data_and_defaults_off(tmp_path: Path) -> None:
    path = tmp_path / "clinic.db"
    connection = sqlite3.connect(path)
    # Migration 15 rebuilds tables; it needs the same pragmas Store
    # sets when applying it, or references follow the renamed tables.
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.execute("PRAGMA legacy_alter_table = ON")
    for version, script in MIGRATIONS:
        if version <= 15:
            connection.executescript(script)
            connection.execute(f"PRAGMA user_version = {version}")
    stamp = "2026-01-01T00:00:00Z"
    connection.executemany(
        "INSERT INTO owners VALUES (?, ?, ?, NULL, NULL, ?)",
        [(1, "Ada", "ada@example.com", stamp)],
    )
    connection.execute(
        "INSERT INTO animals VALUES (1, 1, 'Biscuit', 'dog', NULL, 'female', 1,"
        " NULL, NULL, 8200, ?)",
        (stamp,),
    )
    connection.execute(
        "INSERT INTO staff (id, branch_id, full_name, role, email, active, created_at)"
        " VALUES (1, 1, 'Grace', 'veterinarian', 'grace@example.com', 1, ?)",
        (stamp,),
    )
    connection.execute(
        "INSERT INTO rooms (id, branch_id, name, kind, created_at)"
        " VALUES (1, 1, 'Consult 1', 'consult', ?)",
        (stamp,),
    )
    connection.execute(
        "INSERT INTO appointments VALUES (1, 1, 1, 1, '2026-01-05T10:00:00Z',"
        " '2026-01-05T10:30:00Z', 'check', 'booked', ?)",
        (stamp,),
    )
    connection.commit()
    connection.close()
    with Store(path) as store:
        assert store.schema_version == MIGRATIONS[-1][0] == 16
        assert get_branch_by_code(store, "MAIN")["rota_enforced"] is False
        for table in ("rota_weeks", "shifts", "shift_swaps"):
            count = store.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: S608
            assert count == 0, table
        kept = store.connection.execute("SELECT COUNT(*) FROM appointments").fetchone()[0]
        assert kept == 1
        # Booking with no shifts at all still works: enforcement is off.
        booked = book_appointment(
            store,
            actor=ACTOR,
            animal_id=1,
            veterinarian_id=1,
            room_id=1,
            starts_at="2026-01-05T11:00:00Z",
            duration_minutes=30,
            reason="follow-up",
        )
        assert booked["status"] == "booked"


def _book(store: Store, clinic: dict[str, int], room_id: int, starts_at: str) -> dict[str, Any]:
    return book_appointment(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=clinic["veterinarian_id"],
        room_id=room_id,
        starts_at=starts_at,
        duration_minutes=30,
        reason="check",
    )


def test_enforced_branch_books_only_against_published_cover(
    store: Store, clinic: dict[str, int]
) -> None:
    create_branch(store, actor=ACTOR, code="NORTH", name="North site")
    north_room = create_room(store, actor=ACTOR, name="Consult 1", kind="consult", branch="NORTH")
    # Enforcement off: the home-branch rule refuses a visiting vet.
    with pytest.raises(ValidationError, match="home branch"):
        _book(store, clinic, int(north_room["id"]), "2026-01-05T10:00:00Z")
    set_rota_enforcement(store, actor="manager", branch="NORTH", enabled=True)
    # Enforced but no shift, then only a planned shift: still refused.
    with pytest.raises(ConflictError, match="enforces its rota"):
        _book(store, clinic, int(north_room["id"]), "2026-01-05T10:00:00Z")
    shift = add(
        store, clinic["veterinarian_id"], "2026-01-05T08:00:00Z", "2026-01-05T16:00:00Z", "NORTH"
    )
    with pytest.raises(ConflictError, match="enforces its rota"):
        _book(store, clinic, int(north_room["id"]), "2026-01-05T10:00:00Z")
    publish_week(store, actor="manager", branch="NORTH", week_start="2026-01-05")
    booked = _book(store, clinic, int(north_room["id"]), "2026-01-05T10:00:00Z")
    assert booked["branch_code"] == "NORTH" and booked["status"] == "booked"
    # Rescheduling outside the shift refuses; inside it moves.
    with pytest.raises(ConflictError, match="enforces its rota"):
        reschedule_appointment(
            store, actor=ACTOR, appointment_id=int(booked["id"]), starts_at="2026-01-06T10:00:00Z"
        )
    moved = reschedule_appointment(
        store, actor=ACTOR, appointment_id=int(booked["id"]), starts_at="2026-01-05T11:00:00Z"
    )
    assert moved["starts_at"] == "2026-01-05T11:00:00Z"
    # The covering shift cannot be cancelled under the booking.
    with pytest.raises(InvalidStateError, match="covers 1 booked appointment"):
        cancel_shift(store, actor=ACTOR, shift_id=int(shift["id"]), reason="sick")
    change_status(store, actor=ACTOR, appointment_id=int(booked["id"]), new_status="cancelled")
    assert (
        cancel_shift(store, actor=ACTOR, shift_id=int(shift["id"]), reason="sick")["status"]
        == "cancelled"
    )


def test_waitlist_promotion_respects_rota_enforcement(store: Store, clinic: dict[str, int]) -> None:
    create_branch(store, actor=ACTOR, code="NORTH", name="North site")
    north_room = create_room(store, actor=ACTOR, name="Consult 1", kind="consult", branch="NORTH")
    set_rota_enforcement(store, actor="manager", branch="NORTH", enabled=True)
    # A visiting vet preference is allowed to wait at an enforced branch.
    entry = add_waitlist_entry(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        earliest_at="2026-01-05T09:00:00Z",
        latest_at="2026-01-05T12:00:00Z",
        duration_minutes=30,
        reason="limp",
        veterinarian_id=clinic["veterinarian_id"],
        room_id=int(north_room["id"]),
    )
    with pytest.raises(ConflictError, match="enforces its rota"):
        promote_waitlist_entry(
            store, actor=ACTOR, entry_id=int(entry["id"]), starts_at="2026-01-05T10:00:00Z"
        )
    add(store, clinic["veterinarian_id"], "2026-01-05T08:00:00Z", "2026-01-05T16:00:00Z", "NORTH")
    publish_week(store, actor="manager", branch="NORTH", week_start="2026-01-05")
    promoted = promote_waitlist_entry(
        store, actor=ACTOR, entry_id=int(entry["id"]), starts_at="2026-01-05T10:00:00Z"
    )
    assert promoted["entry"]["status"] == "booked"
    assert promoted["appointment"]["branch_code"] == "NORTH"


def _published_pair(store: Store, clinic: dict[str, int]) -> tuple[int, int, int]:
    """Two vets, published shifts on consecutive days; returns ids."""
    second = create_staff(
        store,
        actor=ACTOR,
        full_name="Second Vet",
        role="veterinarian",
        email="second@example.com",
    )
    mine = add(store, clinic["veterinarian_id"], "2026-01-05T08:00:00Z", "2026-01-05T16:00:00Z")
    theirs = add(store, int(second["id"]), "2026-01-06T08:00:00Z", "2026-01-06T16:00:00Z")
    publish_week(store, actor="manager", branch="MAIN", week_start="2026-01-05")
    return int(mine["id"]), int(theirs["id"]), int(second["id"])


def test_swap_lifecycle_exchanges_staff_atomically(store: Store, clinic: dict[str, int]) -> None:
    mine, theirs, second_id = _published_pair(store, clinic)
    swap = request_swap(store, actor=ACTOR, shift_id=mine, counterpart_shift_id=theirs)
    assert swap["status"] == "pending_counterpart"
    assert swap["requested_by_staff_id"] == clinic["veterinarian_id"]
    assert swap["counterpart_staff_id"] == second_id
    with pytest.raises(ConflictError, match="already pending"):
        request_swap(store, actor=ACTOR, shift_id=theirs, counterpart_shift_id=mine)
    with pytest.raises(ValidationError, match="only counterpart"):
        respond_swap(
            store,
            actor=ACTOR,
            swap_id=int(swap["id"]),
            staff_id=clinic["veterinarian_id"],
            accept=True,
        )
    with pytest.raises(InvalidStateError, match="not awaiting a manager"):
        decide_swap(store, actor="manager", swap_id=int(swap["id"]), approve=True)
    accepted = respond_swap(
        store, actor=ACTOR, swap_id=int(swap["id"]), staff_id=second_id, accept=True
    )
    assert accepted["status"] == "pending_manager"
    approved = decide_swap(store, actor="manager", swap_id=int(swap["id"]), approve=True)
    assert approved["status"] == "approved" and approved["decided_by"] == "manager"
    assert get_shift(store, mine)["staff_id"] == second_id
    assert get_shift(store, theirs)["staff_id"] == clinic["veterinarian_id"]
    assert [s["id"] for s in list_swaps(store, staff_id=second_id)] == [swap["id"]]
    with pytest.raises(InvalidStateError, match="is approved and final"):
        cancel_swap(store, actor=ACTOR, swap_id=int(swap["id"]), staff_id=clinic["veterinarian_id"])


def test_swap_decline_reject_and_cancel_paths(store: Store, clinic: dict[str, int]) -> None:
    mine, theirs, second_id = _published_pair(store, clinic)
    declined = request_swap(store, actor=ACTOR, shift_id=mine, counterpart_shift_id=theirs)
    result = respond_swap(
        store, actor=ACTOR, swap_id=int(declined["id"]), staff_id=second_id, accept=False
    )
    assert result["status"] == "rejected"
    cancelled = request_swap(store, actor=ACTOR, shift_id=mine, counterpart_shift_id=theirs)
    with pytest.raises(ValidationError, match="only the requester"):
        cancel_swap(store, actor=ACTOR, swap_id=int(cancelled["id"]), staff_id=second_id)
    result = cancel_swap(
        store,
        actor=ACTOR,
        swap_id=int(cancelled["id"]),
        staff_id=clinic["veterinarian_id"],
    )
    assert result["status"] == "cancelled"
    rejected = request_swap(store, actor=ACTOR, shift_id=mine, counterpart_shift_id=theirs)
    respond_swap(store, actor=ACTOR, swap_id=int(rejected["id"]), staff_id=second_id, accept=True)
    result = decide_swap(store, actor="manager", swap_id=int(rejected["id"]), approve=False)
    assert result["status"] == "rejected"
    # Nothing moved through any of the refused paths.
    assert get_shift(store, mine)["staff_id"] == clinic["veterinarian_id"]


def test_swap_request_rules_and_approval_revalidation(store: Store, clinic: dict[str, int]) -> None:
    mine, theirs, second_id = _published_pair(store, clinic)
    nurse_shift = add(store, clinic["nurse_id"], "2026-01-07T08:00:00Z", "2026-01-07T16:00:00Z")
    # nurse_shift was added to the published week, so it is published.
    with pytest.raises(ValidationError, match="cannot swap with a nurse"):
        request_swap(store, actor=ACTOR, shift_id=mine, counterpart_shift_id=int(nurse_shift["id"]))
    with pytest.raises(ValidationError, match="swapped with itself"):
        request_swap(store, actor=ACTOR, shift_id=mine, counterpart_shift_id=mine)
    draft = add(store, clinic["veterinarian_id"], "2026-01-12T08:00:00Z", "2026-01-12T16:00:00Z")
    with pytest.raises(InvalidStateError, match="only published shifts swap"):
        request_swap(store, actor=ACTOR, shift_id=int(draft["id"]), counterpart_shift_id=theirs)
    # Approval re-checks rest: give the second vet a shift ending 1h
    # before the requester's Monday shift starts... in the prior week.
    add(store, second_id, "2026-01-04T20:00:00Z", "2026-01-05T07:00:00Z")
    swap = request_swap(store, actor=ACTOR, shift_id=mine, counterpart_shift_id=theirs)
    respond_swap(store, actor=ACTOR, swap_id=int(swap["id"]), staff_id=second_id, accept=True)
    with pytest.raises(ConflictError, match="minutes of rest"):
        decide_swap(store, actor="manager", swap_id=int(swap["id"]), approve=True)
    # The failed approval changed nothing and left the swap pending.
    assert get_shift(store, mine)["staff_id"] == clinic["veterinarian_id"]

    assert get_swap(store, int(swap["id"]))["status"] == "pending_manager"


def test_coverage_report_exact_gaps_and_role_minutes(store: Store, clinic: dict[str, int]) -> None:
    create_branch(store, actor=ACTOR, code="NORTH", name="North site")
    # Vet 08:00-12:00 and nurse 09:00-17:00 at MAIN on Monday, published.
    add(store, clinic["veterinarian_id"], "2026-01-05T08:00:00Z", "2026-01-05T12:00:00Z")
    add(store, clinic["nurse_id"], "2026-01-05T09:00:00Z", "2026-01-05T17:00:00Z")
    publish_week(store, actor="manager", branch="MAIN", week_start="2026-01-05")
    # A planned (unpublished) NORTH vet shift covers nobody.
    add(store, clinic["veterinarian_id"], "2026-01-06T08:00:00Z", "2026-01-06T20:00:00Z", "NORTH")
    report = coverage_report(store, from_date="2026-01-05", to_date="2026-01-06")
    assert report["operating_window"] == {"opens": "08:00", "closes": "20:00"}
    main_monday = next(
        d for d in report["days"] if d["branch_code"] == "MAIN" and d["date"] == "2026-01-05"
    )
    assert main_monday["shifts"] == 2
    assert main_monday["staff_by_role"] == {
        "veterinarian": 1,
        "nurse": 1,
        "receptionist": 0,
    }
    assert main_monday["minutes_by_role"] == {
        "veterinarian": 240,
        "nurse": 480,
        "receptionist": 0,
    }
    # Window is 720 minutes; the vet covers 08:00-12:00, gap is 480.
    assert main_monday["vet_covered_minutes"] == 240
    assert main_monday["vet_gap_minutes"] == 480
    north_monday = next(
        d for d in report["days"] if d["branch_code"] == "NORTH" and d["date"] == "2026-01-05"
    )
    assert north_monday["vet_gap_minutes"] == 720 and north_monday["shifts"] == 0
    assert {"branch_code": "NORTH", "date": "2026-01-06"} in report["days_without_vet"]
    assert report["total_vet_gap_minutes"] == 480 + 720 + 720 + 720
    only_north = coverage_report(
        store, from_date="2026-01-05", to_date="2026-01-05", branch="NORTH"
    )
    assert [d["branch_code"] for d in only_north["days"]] == ["NORTH"]


def test_staff_hours_report_overtime_and_week_split(store: Store, clinic: dict[str, int]) -> None:
    vet = clinic["veterinarian_id"]
    for day in range(5, 10):  # 40 hours Monday to Friday
        add(store, vet, f"2026-01-{day:02d}T08:00:00Z", f"2026-01-{day:02d}T16:00:00Z")
    add(store, vet, "2026-01-10T08:00:00Z", "2026-01-10T12:00:00Z")  # +4h Saturday
    # Sunday night crossing into next week: 3h here, 4h there.
    add(store, vet, "2026-01-11T21:00:00Z", "2026-01-12T04:00:00Z")
    add(store, clinic["nurse_id"], "2026-01-05T08:00:00Z", "2026-01-05T16:00:00Z")
    report = staff_hours_report(store, week_start="2026-01-08")  # Thursday, same week
    assert report["week_start"] == "2026-01-05"
    by_name = {item["staff_name"]: item for item in report["staff"]}
    grace = by_name["Grace Hopper"]
    assert grace["minutes"] == 47 * 60 and grace["overtime_minutes"] == 7 * 60
    assert grace["shifts"] == 7 and grace["branches"] == ["MAIN"]
    assert by_name["Alan Turing"]["minutes"] == 480
    assert by_name["Alan Turing"]["overtime_minutes"] == 0
    assert report["total_minutes"] == 47 * 60 + 480
    next_week = staff_hours_report(store, week_start="2026-01-12")
    assert next_week["staff"][0]["minutes"] == 240
    assert next_week["total_overtime_minutes"] == 0


def test_rota_cli_text_json_and_exit_codes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "clinic.db"

    def cli(*argv: str, actor: str = "manager") -> int:
        return main(["--db", str(db), "--actor", actor, *argv])

    def rota_add(starts_at: str, ends_at: str) -> int:
        return cli(
            "--json",
            "rota",
            "add",
            "--staff-id",
            "1",
            "--starts-at",
            starts_at,
            "--ends-at",
            ends_at,
        )

    assert cli("init") == 0
    capsys.readouterr()
    assert cli(*STAFF_ADD) == 0
    assert "full_name=Grace" in capsys.readouterr().out
    assert rota_add("2026-01-05T08:00:00Z", "2026-01-05T16:00:00Z") == 0
    shift = json.loads(capsys.readouterr().out)
    assert shift["status"] == "planned" and shift["branch_code"] == "MAIN"
    # Overlap is a conflict: exit 1, typed JSON error on stderr.
    assert rota_add("2026-01-05T10:00:00Z", "2026-01-05T12:00:00Z") == 1
    assert json.loads(capsys.readouterr().err)["error"] == "conflict"
    # Bad input is exit 2.
    assert rota_add("not-a-time", "2026-01-05T12:00:00Z") == 2
    assert "validation_error" in capsys.readouterr().err
    assert cli("rota", "publish", "--week", "2026-01-05") == 0
    assert "shifts_published=1" in capsys.readouterr().out
    assert cli("rota", "enforcement", "MAIN", "on") == 0
    assert "rota_enforced=True" in capsys.readouterr().out
    assert cli("--json", "rota", "coverage", "--from", "2026-01-05", "--to", "2026-01-05") == 0
    coverage = json.loads(capsys.readouterr().out)
    assert coverage["days"][0]["vet_gap_minutes"] == 240
    assert cli("--json", "rota", "hours", "--week", "2026-01-05") == 0
    hours = json.loads(capsys.readouterr().out)
    assert hours["staff"][0]["minutes"] == 480
    assert cli("rota", "list", "--status", "published") == 0
    assert "status=published" in capsys.readouterr().out
    assert cli("rota", "show", "999") == 1
    assert "not_found" in capsys.readouterr().err


def test_rota_publish_is_manager_only_in_strict_mode(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "clinic.db"

    def cli(actor: str, *argv: str) -> int:
        return main(["--db", str(db), "--actor", actor, *argv])

    assert cli("root", "init") == 0
    assert cli("root", "actor", "add", "--name", "root", "--role", "admin") == 0
    assert cli("root", "actor", "add", "--name", "desk", "--role", "receptionist") == 0
    assert cli("root", "settings", "strict-actor", "--on") == 0
    capsys.readouterr()
    assert cli("desk", "rota", "publish", "--week", "2026-01-05") == 1
    assert "cannot run 'rota publish'" in capsys.readouterr().err
    assert cli("desk", "rota", "enforcement", "MAIN", "on") == 1
    assert "cannot run 'rota enforcement'" in capsys.readouterr().err
    # Reads stay open to anyone, registered or not.
    assert cli("mallory", "rota", "coverage", "--from", "2026-01-05", "--to", "2026-01-05") == 0
    capsys.readouterr()


def test_rota_exports_snapshot_and_health_counts(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    mine, theirs, _second = _published_pair(store, clinic)
    swap = request_swap(store, actor=ACTOR, shift_id=mine, counterpart_shift_id=theirs)
    shifts_path = tmp_path / "shifts.json"
    outcome = export_entity(store, entity="shifts", export_format="json", out_path=str(shifts_path))
    assert outcome["rows"] == 2
    exported = json.loads(shifts_path.read_text(encoding="utf-8"))
    assert [row["status"] for row in exported] == ["published", "published"]
    snapshot_path = tmp_path / "snapshot.json"
    export_snapshot(store, out_path=str(snapshot_path))
    tables = json.loads(snapshot_path.read_text(encoding="utf-8"))["tables"]
    assert tables["rota_weeks"][0]["week_start"] == "2026-01-05"
    assert tables["shift_swaps"][0]["id"] == swap["id"]
    assert tables["branches"][0]["rota_enforced"] == 0
    counts = health_report(store)["counts"]
    assert counts["rota_weeks"] == 1 and counts["shifts"] == 2 and counts["shift_swaps"] == 1
