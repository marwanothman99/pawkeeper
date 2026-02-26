"""Referrals: destinations, segregation, expiry, scheduling, reports."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    ACTOR,
    assert_export_only,
    create_inactive_veterinarian,
    create_second_animal,
    database_at_schema,
    ok_cli_as,
    ok_json_as,
    run_cli_as,
    seed_cli_clinic,
    table_names,
)
from vetora.branches import create_branch, deactivate_branch
from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from vetora.health import health_report
from vetora.referral_lifecycle import expire_referrals, transition_referral
from vetora.referral_records import (
    add_referral_document,
    add_referral_note,
    list_referral_documents,
    list_referral_notes,
)
from vetora.referrals import (
    awaiting_referrals,
    create_referral,
    get_referral,
    list_referrals,
)
from vetora.registry import create_room, create_staff
from vetora.scheduling import book_appointment, change_status
from vetora.store import Store
from vetora.validation import utc_today

SENT = "2026-01-05T09:00:00Z"
EAST_ACTOR = "east-reception"


@pytest.fixture()
def east(store: Store) -> dict[str, int]:
    """A second branch with its own veterinarian and consult room."""
    branch = create_branch(store, actor=ACTOR, code="EAST", name="Eastgate")
    vet = create_staff(
        store,
        actor=ACTOR,
        full_name="Erin East",
        role="veterinarian",
        email="erin@example.com",
        branch="EAST",
    )
    room = create_room(store, actor=ACTOR, name="Consult 1", kind="consult", branch="EAST")
    return {"branch_id": branch["id"], "vet_id": vet["id"], "room_id": room["id"]}


def make(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "referring_vet_id": clinic["veterinarian_id"],
        "specialty": "cardiology",
        "urgency": "routine",
        "reason": "heart murmur",
        "clinical_summary": "Grade 3 murmur, bright, eating well",
        "to_branch": "EAST",
    }
    return create_referral(store, **{**values, **overrides})


def move(store: Store, referral_id: int, status: str, **overrides: Any) -> dict[str, Any]:
    values = {"actor": ACTOR, "referral_id": referral_id, "new_status": status}
    return transition_referral(store, **{**values, **overrides})


def sent(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    referral = make(store, clinic, **overrides)
    if referral["urgency"] != "routine":
        add_referral_document(
            store,
            actor=ACTOR,
            referral_id=referral["id"],
            kind="history",
            reference="history-1",
        )
    return move(store, referral["id"], "sent", at=SENT)


def accepted(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    referral = sent(store, clinic, **overrides)
    return move(store, referral["id"], "accepted", actor=EAST_ACTOR, at="2026-01-05T11:00:00Z")


def east_appointment(
    store: Store, clinic: dict[str, int], east: dict[str, int], **overrides: Any
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "veterinarian_id": east["vet_id"],
        "room_id": east["room_id"],
        "starts_at": "2026-01-07T10:00:00Z",
        "duration_minutes": 30,
        "reason": "cardiology referral",
    }
    return book_appointment(store, **{**values, **overrides})


def test_create_defaults_listing_and_show(
    store: Store, clinic: dict[str, int], east: dict[str, int]
) -> None:
    referral = make(store, clinic, receiving_vet_id=east["vet_id"], from_branch="MAIN")
    assert referral["status"] == "draft" and referral["urgency"] == "routine"
    assert referral["from_branch_code"] == "MAIN" and referral["to_branch_code"] == "EAST"
    assert referral["external_specialist"] is None
    assert referral["receiving_vet_name"] == "Erin East"
    assert referral["animal_name"] == "Biscuit" and referral["owner_id"] == clinic["owner_id"]
    assert referral["document_count"] == 0 and referral["note_count"] == 0
    assert referral["sent_at"] is None and referral["appointment_id"] is None
    external = make(store, clinic, to_branch=None, external_specialist="Dr Outside, Cardiology")
    assert external["to_branch_id"] is None and external["to_branch_code"] is None
    assert [row["id"] for row in list_referrals(store, to_branch="EAST")] == [referral["id"]]
    assert [row["id"] for row in list_referrals(store, from_branch="MAIN")] == [
        external["id"],
        referral["id"],
    ]
    assert len(list_referrals(store, animal_id=clinic["animal_id"], status="draft")) == 2
    assert list_referrals(store, urgency="emergency") == []
    for filters in ({"status": "lost"}, {"urgency": "whenever"}, {"limit": 0}):
        with pytest.raises(ValidationError):
            list_referrals(store, **filters)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="referral 999"):
        get_referral(store, 999)
    with pytest.raises(ValidationError, match="positive"):
        get_referral(store, 0)


def test_destination_must_be_exactly_one_and_elsewhere(
    store: Store, clinic: dict[str, int], east: dict[str, int]
) -> None:
    cases: list[dict[str, Any]] = [
        {"to_branch": None},
        {"external_specialist": "Dr Outside"},
        {"to_branch": None, "external_specialist": "  "},
        {"to_branch": "MAIN"},
        {
            "to_branch": None,
            "external_specialist": "Dr Outside",
            "receiving_vet_id": east["vet_id"],
        },
        {"to_branch": "NOPE"},
        {"from_branch": "EAST"},
    ]
    for overrides in cases:
        with pytest.raises((ValidationError, NotFoundError)):
            make(store, clinic, **overrides)
    create_branch(store, actor=ACTOR, code="WEST", name="Westgate", status="inactive")
    with pytest.raises(InvalidStateError, match="inactive"):
        make(store, clinic, to_branch="WEST")


def test_veterinarian_and_field_rules(
    store: Store, clinic: dict[str, int], east: dict[str, int]
) -> None:
    inactive = create_inactive_veterinarian(store)
    cases: list[dict[str, Any]] = [
        {"referring_vet_id": clinic["nurse_id"]},
        {"receiving_vet_id": clinic["veterinarian_id"]},
        {"receiving_vet_id": clinic["nurse_id"]},
        {"specialty": " "},
        {"reason": ""},
        {"clinical_summary": "  "},
        {"urgency": "whenever"},
        {"actor": " "},
        {"expires_on": "2020-01-01"},
        {"expires_on": "next week"},
    ]
    for overrides in cases:
        with pytest.raises(ValidationError):
            make(store, clinic, **overrides)
    with pytest.raises(InvalidStateError, match="inactive"):
        make(store, clinic, referring_vet_id=inactive["id"])
    with pytest.raises(NotFoundError, match="animal 999"):
        make(store, clinic, animal_id=999)


def test_urgency_expiry_defaults_and_override(
    store: Store, clinic: dict[str, int], east: dict[str, int]
) -> None:
    today = utc_today()
    for urgency, days in (("emergency", 2), ("urgent", 14), ("routine", 60)):
        referral = make(store, clinic, urgency=urgency)
        assert referral["expires_on"] == (today + timedelta(days=days)).isoformat()
    chosen = (today + timedelta(days=30)).isoformat()
    assert make(store, clinic, urgency="emergency", expires_on=chosen)["expires_on"] == chosen


def test_send_document_checklist_by_urgency(
    store: Store, clinic: dict[str, int], east: dict[str, int]
) -> None:
    urgent = make(store, clinic, urgency="urgent")
    with pytest.raises(InvalidStateError, match="at least one attached document"):
        move(store, urgent["id"], "sent", at=SENT)
    document = add_referral_document(
        store, actor=ACTOR, referral_id=urgent["id"], kind="lab", reference="lab-42"
    )
    assert document["recorded_by"] == ACTOR
    with pytest.raises(ConflictError, match="already has lab document"):
        add_referral_document(
            store, actor=ACTOR, referral_id=urgent["id"], kind="lab", reference="lab-42"
        )
    for overrides in ({"kind": "xray"}, {"reference": " "}, {"actor": " "}):
        values = {"actor": ACTOR, "referral_id": urgent["id"], "kind": "lab", "reference": "lab-43"}
        with pytest.raises(ValidationError):
            add_referral_document(store, **{**values, **overrides})
    with pytest.raises(NotFoundError, match="referral 999"):
        add_referral_document(store, actor=ACTOR, referral_id=999, kind="lab", reference="lab-1")
    moved = move(store, urgent["id"], "sent", at=SENT)
    assert moved["sent_at"] == SENT and moved["sent_by"] == ACTOR
    assert moved["document_count"] == 1
    routine = make(store, clinic)
    assert move(store, routine["id"], "sent", at=SENT)["status"] == "sent"
    assert [row["kind"] for row in list_referral_documents(store, urgent["id"])] == ["lab"]
    with pytest.raises(NotFoundError, match="referral 999"):
        list_referral_documents(store, 999)


def test_segregation_and_response_window(
    store: Store, clinic: dict[str, int], east: dict[str, int]
) -> None:
    referral = sent(store, clinic)
    for status, extra in (("accepted", {}), ("declined", {"reason": "full"})):
        with pytest.raises(InvalidStateError, match="segregation of duties"):
            move(store, referral["id"], status, at="2026-01-05T10:00:00Z", **extra)
    with pytest.raises(ValidationError, match="before the referral was sent"):
        move(store, referral["id"], "accepted", actor=EAST_ACTOR, at="2026-01-05T08:00:00Z")
    with pytest.raises(InvalidStateError, match="can no longer be accepted"):
        move(store, referral["id"], "accepted", actor=EAST_ACTOR, at="2099-01-05T10:00:00Z")
    done = move(store, referral["id"], "accepted", actor=EAST_ACTOR, at="2026-01-05T11:00:00Z")
    assert done["responded_by"] == EAST_ACTOR and done["responded_at"].endswith("11:00:00Z")
    # External answers are recorded by the sending clinic: no segregation.
    external = sent(store, clinic, to_branch=None, external_specialist="Dr Outside")
    assert move(store, external["id"], "accepted", at="2026-01-05T12:00:00Z")["status"] == (
        "accepted"
    )
    # A late decline is still recorded; only acceptance is window-bound.
    late = sent(store, clinic)
    declined = move(
        store,
        late["id"],
        "declined",
        actor=EAST_ACTOR,
        reason="no capacity",
        at="2099-01-05T10:00:00Z",
    )
    assert declined["decline_reason"] == "no capacity"


def test_state_machine_and_transition_inputs(
    store: Store, clinic: dict[str, int], east: dict[str, int]
) -> None:
    draft = make(store, clinic)
    for status, extra in (
        ("accepted", {}),
        ("declined", {"reason": "x"}),
        ("scheduled", {"appointment_id": 1}),
        ("completed", {"outcome": "x"}),
    ):
        with pytest.raises(InvalidStateError, match="cannot become"):
            move(store, draft["id"], status, actor=EAST_ACTOR, **extra)
    referral = sent(store, clinic)
    with pytest.raises(InvalidStateError, match="cannot become completed"):
        move(store, referral["id"], "completed", outcome="Done")
    cases: list[dict[str, Any]] = [
        {"new_status": "sent", "reason": "why"},
        {"new_status": "accepted", "outcome": "Done"},
        {"new_status": "declined"},
        {"new_status": "scheduled"},
        {"new_status": "completed"},
        {"new_status": "cancelled"},
        {"new_status": "expired"},
        {"new_status": "draft"},
        {"new_status": "lost"},
        {"new_status": "accepted", "actor": " "},
    ]
    for case in cases:
        values = {"actor": ACTOR, "referral_id": referral["id"], **case}
        with pytest.raises(ValidationError):
            transition_referral(store, **values)
    declined = move(store, referral["id"], "declined", actor=EAST_ACTOR, reason="full")
    assert declined["status"] == "declined"
    with pytest.raises(InvalidStateError, match="it is final"):
        move(store, referral["id"], "cancelled", reason="changed mind")


def test_schedule_linkage_rules(store: Store, clinic: dict[str, int], east: dict[str, int]) -> None:
    referral = accepted(store, clinic, receiving_vet_id=east["vet_id"])
    cat = create_second_animal(store, clinic)
    other_vet = create_staff(
        store,
        actor=ACTOR,
        full_name="Eve East",
        role="veterinarian",
        email="eve@example.com",
        branch="EAST",
    )
    wrong_animal = east_appointment(
        store, clinic, east, animal_id=cat["id"], starts_at="2026-01-07T11:00:00Z"
    )
    wrong_vet = east_appointment(
        store, clinic, east, veterinarian_id=other_vet["id"], starts_at="2026-01-07T12:00:00Z"
    )
    too_early = east_appointment(store, clinic, east, starts_at="2026-01-04T10:00:00Z")
    cancelled = east_appointment(store, clinic, east, starts_at="2026-01-07T13:00:00Z")
    change_status(store, actor=ACTOR, appointment_id=cancelled["id"], new_status="cancelled")
    attempts = [
        (wrong_animal["id"], ValidationError, "different animal"),
        (wrong_vet["id"], ValidationError, "receiving veterinarian"),
        (too_early["id"], ValidationError, "after the referral was sent"),
        (cancelled["id"], InvalidStateError, "link a booked one"),
        (999, NotFoundError, "appointment 999"),
    ]
    for appointment_id, error, message in attempts:
        with pytest.raises(error, match=message):
            move(store, referral["id"], "scheduled", appointment_id=appointment_id)
    good = east_appointment(store, clinic, east)
    scheduled = move(store, referral["id"], "scheduled", appointment_id=good["id"])
    assert scheduled["appointment_id"] == good["id"]
    assert scheduled["appointment_starts_at"] == "2026-01-07T10:00:00Z"
    second = accepted(store, clinic, receiving_vet_id=east["vet_id"])
    with pytest.raises(ConflictError, match="already serves referral"):
        move(store, second["id"], "scheduled", appointment_id=good["id"])


def test_schedule_without_named_receiver_needs_destination_branch(
    store: Store, clinic: dict[str, int], east: dict[str, int]
) -> None:
    referral = accepted(store, clinic)
    home = book_appointment(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=clinic["veterinarian_id"],
        room_id=clinic["room_id"],
        starts_at="2026-01-07T10:00:00Z",
        duration_minutes=30,
        reason="check",
    )
    with pytest.raises(ValidationError, match="destination branch EAST"):
        move(store, referral["id"], "scheduled", appointment_id=home["id"])
    visit = east_appointment(store, clinic, east, starts_at="2026-01-07T12:00:00Z")
    assert (
        move(store, referral["id"], "scheduled", appointment_id=visit["id"])["status"]
        == "scheduled"
    )


def test_complete_requires_outcome_after_appointment(
    store: Store, clinic: dict[str, int], east: dict[str, int]
) -> None:
    referral = accepted(store, clinic, receiving_vet_id=east["vet_id"])
    visit = east_appointment(store, clinic, east)
    move(store, referral["id"], "scheduled", appointment_id=visit["id"])
    with pytest.raises(ValidationError, match="before the linked appointment"):
        move(store, referral["id"], "completed", outcome="Seen", at="2026-01-07T09:00:00Z")
    done = move(
        store,
        referral["id"],
        "completed",
        outcome="Echo normal; recheck in a year",
        at="2026-01-07T11:00:00Z",
    )
    assert done["outcome"].startswith("Echo normal")
    with pytest.raises(InvalidStateError, match="document checklist is closed"):
        add_referral_document(
            store, actor=ACTOR, referral_id=referral["id"], kind="other", reference="late-1"
        )
    note = add_referral_note(
        store, actor=EAST_ACTOR, referral_id=referral["id"], body="Report sent to referring vet"
    )
    assert note["author"] == EAST_ACTOR
    assert get_referral(store, referral["id"])["note_count"] == 1


def test_cancel_from_every_non_final_state(
    store: Store, clinic: dict[str, int], east: dict[str, int]
) -> None:
    draft = make(store, clinic)
    awaiting = sent(store, clinic)
    agreed = accepted(store, clinic, receiving_vet_id=east["vet_id"])
    booked = accepted(store, clinic, receiving_vet_id=east["vet_id"])
    visit = east_appointment(store, clinic, east)
    move(store, booked["id"], "scheduled", appointment_id=visit["id"])
    for referral in (draft, awaiting, agreed, booked):
        cancelled = move(store, referral["id"], "cancelled", reason="owner declined")
        assert cancelled["cancel_reason"] == "owner declined"
    with pytest.raises(InvalidStateError, match="timeline is closed"):
        add_referral_note(store, actor=ACTOR, referral_id=draft["id"], body="too late")


def test_expire_sweep_and_stale_draft(
    store: Store, clinic: dict[str, int], east: dict[str, int]
) -> None:
    soon = (utc_today() + timedelta(days=1)).isoformat()
    stale_sent = sent(store, clinic, expires_on=soon)
    draft = make(store, clinic, expires_on=soon)
    agreed = accepted(store, clinic, expires_on=soon)
    fresh = sent(store, clinic)
    sweep_day = (utc_today() + timedelta(days=2)).isoformat()
    result = expire_referrals(store, actor=ACTOR, on=sweep_day)
    assert result == {"on": sweep_day, "expired": 1, "referral_ids": [stale_sent["id"]]}
    assert get_referral(store, draft["id"])["status"] == "draft"
    assert get_referral(store, agreed["id"])["status"] == "accepted"
    assert get_referral(store, fresh["id"])["status"] == "sent"
    assert expire_referrals(store, actor=ACTOR)["expired"] == 0
    with pytest.raises(InvalidStateError, match="while still a draft"):
        move(store, draft["id"], "sent", at=f"{sweep_day}T09:00:00Z")
    for overrides in ({"actor": " "}, {"on": "tomorrow"}):
        with pytest.raises(ValidationError):
            expire_referrals(store, **{"actor": ACTOR, **overrides})


def test_expire_sweep_batches_many_rows(
    store: Store, clinic: dict[str, int], east: dict[str, int]
) -> None:
    soon = (utc_today() + timedelta(days=1)).isoformat()
    stale = [sent(store, clinic, expires_on=soon) for _ in range(3)]
    sweep_day = (utc_today() + timedelta(days=2)).isoformat()
    result = expire_referrals(store, actor=ACTOR, on=sweep_day)
    assert result["expired"] == 3
    assert result["referral_ids"] == [row["id"] for row in stale]
    assert [get_referral(store, row["id"])["status"] for row in stale] == ["expired"] * 3
    audits = store.connection.execute(
        "SELECT entity_id, detail FROM audit_log WHERE entity = 'referral'"
        " AND detail = 'sent -> expired' ORDER BY entity_id"
    ).fetchall()
    assert [tuple(row) for row in audits] == [(row["id"], "sent -> expired") for row in stale]


def test_awaiting_report_by_urgency_and_destination(
    store: Store, clinic: dict[str, int], east: dict[str, int]
) -> None:
    soon = (utc_today() + timedelta(days=1)).isoformat()
    emergency = sent(store, clinic, urgency="emergency", expires_on=soon)
    sent(store, clinic, urgency="urgent")
    sent(store, clinic, to_branch=None, external_specialist="Dr Outside", urgency="urgent")
    sent(store, clinic)
    accepted(store, clinic)
    make(store, clinic)
    report_day = utc_today() + timedelta(days=2)
    report = awaiting_referrals(store, as_of=report_day.isoformat())
    assert report["awaiting"] == 4 and report["overdue"] == 1
    assert report["by_urgency"] == {"routine": 1, "urgent": 2, "emergency": 1}
    assert report["overdue_by_urgency"]["emergency"] == 1
    destinations = {row["destination"]: row["referrals"] for row in report["by_destination"]}
    assert destinations == {"EAST": 3, "Dr Outside": 1}
    first = report["referrals"][0]
    assert first["id"] == emergency["id"] and first["overdue"] is True
    assert first["days_waiting"] == (report_day - date(2026, 1, 5)).days
    assert awaiting_referrals(store, urgency="urgent")["awaiting"] == 2
    assert awaiting_referrals(store, to_branch="EAST")["awaiting"] == 3
    assert awaiting_referrals(store)["as_of"] == utc_today().isoformat()
    for overrides in ({"urgency": "whenever"}, {"limit": 0}, {"as_of": "soon"}):
        with pytest.raises(ValidationError):
            awaiting_referrals(store, **overrides)  # type: ignore[arg-type]


def test_notes_timeline_and_audit(
    store: Store, clinic: dict[str, int], east: dict[str, int]
) -> None:
    referral = make(store, clinic, urgency="urgent")
    add_referral_note(store, actor=ACTOR, referral_id=referral["id"], body="Owner consents")
    add_referral_document(
        store, actor=ACTOR, referral_id=referral["id"], kind="consent", reference="consent-1"
    )
    move(store, referral["id"], "sent", at=SENT)
    add_referral_note(store, actor=EAST_ACTOR, referral_id=referral["id"], body="Triaging today")
    notes = list_referral_notes(store, referral["id"])
    assert [note["body"] for note in notes] == ["Owner consents", "Triaging today"]
    for overrides in ({"body": " "}, {"actor": " "}):
        values = {"actor": ACTOR, "referral_id": referral["id"], "body": "x"}
        with pytest.raises(ValidationError):
            add_referral_note(store, **{**values, **overrides})
    with pytest.raises(NotFoundError, match="referral 999"):
        list_referral_notes(store, 999)
    rows = store.connection.execute(
        "SELECT action FROM audit_log WHERE entity = 'referral' ORDER BY id"
    ).fetchall()
    assert [row[0] for row in rows] == ["create", "note", "document", "status", "note"]


def test_branch_deactivation_blocked_by_open_referral(
    store: Store, clinic: dict[str, int], east: dict[str, int]
) -> None:
    referral = make(store, clinic)
    with pytest.raises(InvalidStateError, match="1 open referral"):
        deactivate_branch(store, actor=ACTOR, ref="EAST")
    move(store, referral["id"], "cancelled", reason="no longer needed")
    assert deactivate_branch(store, actor=ACTOR, ref="EAST")["status"] == "inactive"


def test_transfer_export_only_and_health_counts(
    store: Store, clinic: dict[str, int], east: dict[str, int], tmp_path: Path
) -> None:
    referral = make(store, clinic)
    add_referral_document(
        store, actor=ACTOR, referral_id=referral["id"], kind="history", reference="history-1"
    )
    add_referral_note(store, actor=ACTOR, referral_id=referral["id"], body="Drafted")
    counts = health_report(store)["counts"]
    assert counts["referrals"] == 1 and counts["referral_documents"] == 1
    assert counts["referral_notes"] == 1
    assert_export_only(store, tmp_path, ("referrals", "referral_documents", "referral_notes"))


def test_migration_23_upgrades_a_schema_22_database(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    database_at_schema(path, 22).close()
    with Store(path) as upgraded:
        assert upgraded.schema_version == 39
        assert {"referrals", "referral_documents", "referral_notes"} <= table_names(upgraded)
        assert health_report(upgraded)["counts"]["referrals"] == 0


def test_referral_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    seed_cli_clinic(db)
    ok_cli_as(db, "manager", "branch", "add", "--code", "EAST", "--name", "Eastgate")
    ok_cli_as(
        db,
        "manager",
        "staff",
        "add",
        "--name",
        "Erin East",
        "--role",
        "veterinarian",
        "--email",
        "erin@example.com",
        "--branch",
        "EAST",
    )
    ok_cli_as(
        db, "manager", "room", "add", "--name", "Consult 1", "--kind", "consult", "--branch", "EAST"
    )
    create = (
        "referral",
        "create",
        "--animal-id",
        "1",
        "--referring-vet-id",
        "1",
        "--specialty",
        "cardiology",
        "--urgency",
        "urgent",
        "--reason",
        "murmur",
        "--clinical-summary",
        "Grade 3 murmur",
        "--to-branch",
        "EAST",
        "--receiving-vet-id",
        "2",
    )
    created = ok_json_as(db, ACTOR, capsys, *create)
    assert isinstance(created, dict) and created["status"] == "draft"
    # Urgent without a document: a negative answer, exit 1.
    assert run_cli_as(db, ACTOR, "referral", "send", "1", "--at", SENT) == 1
    capsys.readouterr()
    # No destination at all: unusable input, exit 2.
    assert run_cli_as(db, ACTOR, *create[:-4]) == 2
    capsys.readouterr()
    ok_cli_as(
        db, ACTOR, "referral", "document", "1", "--kind", "history", "--reference", "history-1"
    )
    ok_cli_as(db, ACTOR, "referral", "send", "1", "--at", SENT)
    awaiting = ok_json_as(db, ACTOR, capsys, "referral", "awaiting", "--as-of", "2026-01-06")
    assert isinstance(awaiting, dict) and awaiting["awaiting"] == 1
    # The sender cannot accept their own internal referral.
    assert run_cli_as(db, ACTOR, "referral", "accept", "1") == 1
    capsys.readouterr()
    ok_cli_as(db, EAST_ACTOR, "referral", "accept", "1", "--at", "2026-01-05T11:00:00Z")
    ok_cli_as(
        db,
        ACTOR,
        "appointment",
        "book",
        "--animal-id",
        "1",
        "--veterinarian-id",
        "2",
        "--room-id",
        "1",
        "--starts-at",
        "2026-01-07T10:00:00Z",
        "--duration-minutes",
        "30",
        "--reason",
        "cardiology referral",
    )
    ok_cli_as(db, EAST_ACTOR, "referral", "schedule", "1", "--appointment-id", "1")
    ok_cli_as(db, EAST_ACTOR, "referral", "note", "1", "--body", "Echo booked")
    ok_cli_as(
        db,
        EAST_ACTOR,
        "referral",
        "complete",
        "1",
        "--outcome",
        "Echo normal",
        "--at",
        "2026-01-07T11:00:00Z",
    )
    shown = ok_json_as(db, ACTOR, capsys, "referral", "show", "1")
    assert isinstance(shown, dict) and shown["status"] == "completed"
    listed = ok_json_as(db, ACTOR, capsys, "referral", "list", "--status", "completed")
    assert isinstance(listed, list) and listed[0]["outcome"] == "Echo normal"
    documents = ok_json_as(db, ACTOR, capsys, "referral", "documents", "1")
    assert isinstance(documents, list) and documents[0]["kind"] == "history"
    notes = ok_json_as(db, ACTOR, capsys, "referral", "notes", "1")
    assert isinstance(notes, list) and notes[0]["body"] == "Echo booked"
    swept = ok_json_as(db, ACTOR, capsys, "referral", "expire", "--on", "2099-01-01")
    assert isinstance(swept, dict) and swept["expired"] == 0
    assert run_cli_as(db, ACTOR, "referral", "show", "999") == 1
