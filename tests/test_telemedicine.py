"""Telemedicine consults, consent gating and the note timeline."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    ACTOR,
    STAFF_ADD,
    book_clinic_appointment,
    database_at_schema,
    ok_cli_as,
    ok_json_as,
    run_cli_as,
    table_names,
)
from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from vetora.health import health_report
from vetora.registry import create_animal, create_owner, create_staff
from vetora.scheduling import book_appointment
from vetora.store import Store
from vetora.telemedicine import book_tele_consult, get_tele_consult, list_tele_consults
from vetora.telemedicine_lifecycle import transition_tele_consult
from vetora.telemedicine_records import add_note, list_consents, list_notes, record_consent
from vetora.transfer import export_entity
from vetora.transfer_import import import_entity

START = "2026-03-02T10:00:00Z"


def make_consult(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "veterinarian_id": clinic["veterinarian_id"],
        "channel": "video",
        "starts_at": START,
        "duration_minutes": 30,
        "reason": "skin check",
    }
    return book_tele_consult(store, **{**defaults, **overrides})


def consent(
    store: Store,
    consult_id: int,
    consent_type: str = "treatment",
    status: str = "granted",
    **overrides: Any,
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "consult_id": consult_id,
        "consent_type": consent_type,
        "status": status,
        "method": "electronic",
    }
    return record_consent(store, **{**values, **overrides})


def move(store: Store, consult_id: int, new_status: str, **overrides: Any) -> dict[str, Any]:
    return transition_tele_consult(
        store, actor=ACTOR, consult_id=consult_id, new_status=new_status, **overrides
    )


def ready_consult(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    consult = make_consult(store, clinic, **overrides)
    consent(store, consult["id"])
    if overrides.get("recording_requested"):
        consent(store, consult["id"], "recording")
    return get_tele_consult(store, consult["id"])


def second_vet(store: Store) -> dict[str, Any]:
    return create_staff(
        store,
        actor=ACTOR,
        full_name="Edsger Dijkstra",
        role="veterinarian",
        email="edsger@example.com",
    )


def second_animal(store: Store, clinic: dict[str, int]) -> dict[str, Any]:
    return create_animal(
        store, actor=ACTOR, owner_id=clinic["owner_id"], name="Miso", species="cat"
    )


def test_booking_defaults_branch_and_listing(store: Store, clinic: dict[str, int]) -> None:
    consult = make_consult(store, clinic, branch="MAIN", recording_requested=True)
    assert consult["status"] == "scheduled" and consult["branch_code"] == "MAIN"
    assert consult["ends_at"] == "2026-03-02T10:30:00Z"
    assert consult["recording_requested"] is True and consult["consent_revoked"] is False
    assert consult["owner_id"] == clinic["owner_id"] and consult["animal_name"] == "Biscuit"
    other = make_consult(
        store, clinic, channel="phone", starts_at="2026-03-02T11:00:00Z", reason="follow-up"
    )
    assert other["branch_id"] is None and other["branch_code"] is None
    listed = list_tele_consults(store, animal_id=clinic["animal_id"], channel="phone")
    assert [row["id"] for row in listed] == [other["id"]]
    assert len(list_tele_consults(store, veterinarian_id=clinic["veterinarian_id"])) == 2
    assert [row["id"] for row in list_tele_consults(store, branch="MAIN")] == [consult["id"]]
    assert list_tele_consults(store, status="ready") == []
    for filters in ({"status": "sleeping"}, {"channel": "fax"}, {"limit": 0}):
        with pytest.raises(ValidationError):
            list_tele_consults(store, **filters)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError, match="tele consult 999"):
        get_tele_consult(store, 999)
    with pytest.raises(ValidationError, match="positive"):
        get_tele_consult(store, 0)


def test_booking_validation_and_veterinarian_rules(store: Store, clinic: dict[str, int]) -> None:
    for overrides in (
        {"channel": "fax"},
        {"duration_minutes": 4},
        {"duration_minutes": 241},
        {"duration_minutes": True},
        {"reason": "  "},
        {"starts_at": "2026-03-02T10:00:00"},
        {"actor": " "},
    ):
        with pytest.raises(ValidationError):
            make_consult(store, clinic, **overrides)
    with pytest.raises(ValidationError, match="not a veterinarian"):
        make_consult(store, clinic, veterinarian_id=clinic["nurse_id"])
    inactive = create_staff(
        store,
        actor=ACTOR,
        full_name="Former Vet",
        role="veterinarian",
        email="former@example.com",
        active=False,
    )
    with pytest.raises(InvalidStateError, match="inactive"):
        make_consult(store, clinic, veterinarian_id=inactive["id"])
    with pytest.raises(NotFoundError, match="animal 999"):
        make_consult(store, clinic, animal_id=999)
    with pytest.raises(NotFoundError, match="branch"):
        make_consult(store, clinic, branch="NOPE")


def test_vet_and_animal_overlap_with_tele_consults(store: Store, clinic: dict[str, int]) -> None:
    make_consult(store, clinic)
    cat = second_animal(store, clinic)
    with pytest.raises(ConflictError, match="veterinarian is already booked by tele consult"):
        make_consult(store, clinic, animal_id=cat["id"], starts_at="2026-03-02T10:15:00Z")
    vet2 = second_vet(store)
    with pytest.raises(ConflictError, match="animal is already booked by tele consult"):
        make_consult(store, clinic, veterinarian_id=vet2["id"], starts_at="2026-03-02T10:15:00Z")
    # Half-open: back-to-back with the first consult is fine.
    make_consult(store, clinic, starts_at="2026-03-02T10:30:00Z", reason="next")


def test_cross_conflict_with_in_person_appointments(store: Store, clinic: dict[str, int]) -> None:
    book_clinic_appointment(store, clinic, starts_at=START)
    cat = second_animal(store, clinic)
    with pytest.raises(ConflictError, match="veterinarian is already booked by appointment"):
        make_consult(store, clinic, animal_id=cat["id"], starts_at="2026-03-02T10:15:00Z")
    # And the other way round: a tele consult blocks an appointment.
    make_consult(store, clinic, animal_id=cat["id"], starts_at="2026-03-02T12:00:00Z")
    with pytest.raises(ConflictError, match="veterinarian is already booked by tele consult"):
        book_appointment(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            veterinarian_id=clinic["veterinarian_id"],
            room_id=clinic["room_id"],
            starts_at="2026-03-02T12:15:00Z",
            duration_minutes=30,
            reason="limp",
        )


def test_cancelled_and_failed_free_the_slot_completed_keeps_it(
    store: Store, clinic: dict[str, int]
) -> None:
    consult = make_consult(store, clinic)
    move(store, consult["id"], "cancelled", reason="owner busy", at="2026-03-01T09:00:00Z")
    rebooked = make_consult(store, clinic, reason="rebooked")
    move(store, rebooked["id"], "failed", reason="platform down", at=START)
    third = ready_consult(store, clinic, channel="phone")
    move(store, third["id"], "in_progress", at=START)
    move(store, third["id"], "completed", outcome="Fine", at="2026-03-02T10:20:00Z")
    with pytest.raises(ConflictError, match="tele consult"):
        make_consult(store, clinic, starts_at="2026-03-02T10:15:00Z")


def test_consent_gate_recording_and_data_sharing(store: Store, clinic: dict[str, int]) -> None:
    consult = make_consult(store, clinic, recording_requested=True)
    with pytest.raises(InvalidStateError, match="no granted treatment consent"):
        move(store, consult["id"], "in_progress", meeting_ref="meet-1", at=START)
    row = consent(store, consult["id"])
    assert row["consult_status"] == "consent_pending" and row["current"] is True
    assert row["owner_id"] == clinic["owner_id"]
    with pytest.raises(InvalidStateError, match="cannot become in_progress"):
        move(store, consult["id"], "in_progress", meeting_ref="meet-1", at=START)
    consent(store, consult["id"], "data_sharing", "declined")
    assert get_tele_consult(store, consult["id"])["status"] == "consent_pending"
    row = consent(store, consult["id"], "recording", method="verbal", notes="asked on call")
    assert row["consult_status"] == "ready"
    started = move(store, consult["id"], "in_progress", meeting_ref="meet-1", at=START)
    assert started["status"] == "in_progress" and started["started_at"] == START
    assert started["meeting_ref"] == "meet-1"


def test_declined_treatment_blocks_until_superseded(store: Store, clinic: dict[str, int]) -> None:
    consult = make_consult(store, clinic, channel="phone")
    row = consent(store, consult["id"], status="declined", method="written")
    assert row["consult_status"] == "consent_pending"
    with pytest.raises(InvalidStateError, match="cannot become in_progress"):
        move(store, consult["id"], "in_progress", at=START)
    consent(store, consult["id"])
    history = list_consents(store, consult["id"])
    assert [(row["status"], row["current"]) for row in history] == [
        ("declined", False),
        ("granted", True),
    ]
    assert move(store, consult["id"], "in_progress", at=START)["status"] == "in_progress"


def test_consent_owner_mismatch_and_move_rules(store: Store, clinic: dict[str, int]) -> None:
    consult = make_consult(store, clinic)
    stranger = create_owner(store, actor=ACTOR, full_name="Mallory", email="mallory@example.com")
    with pytest.raises(ValidationError, match="cannot consent"):
        consent(store, consult["id"], owner_id=stranger["id"])
    consent(store, consult["id"], owner_id=clinic["owner_id"])
    with pytest.raises(InvalidStateError, match="already granted"):
        consent(store, consult["id"])
    with pytest.raises(InvalidStateError, match="revoke it rather than declining"):
        consent(store, consult["id"], status="declined")
    with pytest.raises(InvalidStateError, match="only a granted consent can be revoked"):
        consent(store, consult["id"], "recording", "revoked")
    for overrides in (
        {"consent_type": "marketing"},
        {"status": "maybe"},
        {"method": "telepathy"},
        {"actor": " "},
    ):
        with pytest.raises(ValidationError):
            consent(store, consult["id"], **overrides)
    revoked = consent(store, consult["id"], status="revoked")
    assert revoked["consult_status"] == "consent_pending"
    consent(store, consult["id"], at="2026-03-02T09:55:00Z")
    assert get_tele_consult(store, consult["id"])["status"] == "ready"
    with pytest.raises(NotFoundError, match="tele consult 999"):
        list_consents(store, 999)


def test_revocation_mid_consult_forces_wrap_up(store: Store, clinic: dict[str, int]) -> None:
    consult = ready_consult(store, clinic, channel="phone")
    move(store, consult["id"], "in_progress", at=START)
    add_note(store, actor=ACTOR, consult_id=consult["id"], kind="advice", body="Rest")
    consent(store, consult["id"], status="revoked", method="verbal")
    flagged = get_tele_consult(store, consult["id"])
    assert flagged["status"] == "in_progress" and flagged["consent_revoked"] is True
    with pytest.raises(InvalidStateError, match="wrap up"):
        add_note(store, actor=ACTOR, consult_id=consult["id"], kind="advice", body="More rest")
    add_note(store, actor=ACTOR, consult_id=consult["id"], kind="note", body="Owner withdrew")
    consent(store, consult["id"])
    assert get_tele_consult(store, consult["id"])["consent_revoked"] is False
    add_note(
        store,
        actor=ACTOR,
        consult_id=consult["id"],
        kind="prescription_ref",
        body="RX-2026-114",
    )
    done = move(
        store,
        consult["id"],
        "completed",
        outcome="Recovering",
        follow_up_required=True,
        at="2026-03-02T10:25:00Z",
    )
    assert done["outcome"] == "Recovering" and done["follow_up_required"] is True
    assert done["ended_at"] == "2026-03-02T10:25:00Z"
    with pytest.raises(InvalidStateError, match="consent can no longer"):
        consent(store, consult["id"], "data_sharing")


def test_state_machine_and_windows(store: Store, clinic: dict[str, int]) -> None:
    consult = make_consult(store, clinic)
    with pytest.raises(InvalidStateError, match="cannot become completed"):
        move(store, consult["id"], "completed", outcome="Done", at=START)
    with pytest.raises(InvalidStateError, match="cannot be a no-show before"):
        move(store, consult["id"], "no_show", at="2026-03-02T09:59:00Z")
    with pytest.raises(InvalidStateError, match="instead of cancelling"):
        move(store, consult["id"], "cancelled", at="2026-03-02T10:30:00Z")
    no_show = move(store, consult["id"], "no_show", reason="no answer", at=START)
    assert no_show["status"] == "no_show" and no_show["status_reason"] == "no answer"
    with pytest.raises(InvalidStateError, match="it is final"):
        move(store, consult["id"], "cancelled", at=START)
    other = ready_consult(
        store, clinic, channel="chat", starts_at="2026-03-02T12:00:00Z", meeting_ref="chat-9"
    )
    move(store, other["id"], "in_progress", at="2026-03-02T12:00:00Z")
    with pytest.raises(InvalidStateError, match="cannot become cancelled"):
        move(store, other["id"], "cancelled", at="2026-03-02T12:05:00Z")
    failed = move(store, other["id"], "failed", reason="connection lost", at="2026-03-02T12:10:00Z")
    assert failed["ended_at"] == "2026-03-02T12:10:00Z"
    assert failed["status_reason"] == "connection lost"


def test_transition_input_validation(store: Store, clinic: dict[str, int]) -> None:
    consult = ready_consult(store, clinic)
    with pytest.raises(ValidationError, match="needs a meeting ref"):
        move(store, consult["id"], "in_progress", at=START)
    cases: list[dict[str, Any]] = [
        {"new_status": "completed"},
        {"new_status": "cancelled", "outcome": "Done"},
        {"new_status": "cancelled", "follow_up_required": True},
        {"new_status": "failed"},
        {"new_status": "in_progress", "reason": "why"},
        {"new_status": "completed", "outcome": "Done", "meeting_ref": "meet-1"},
        {"new_status": "sleeping"},
        {"new_status": "cancelled", "actor": " "},
    ]
    for case in cases:
        values = {"actor": ACTOR, "consult_id": consult["id"], **case}
        with pytest.raises(ValidationError):
            transition_tele_consult(store, **values)


def test_notes_timeline_rules(store: Store, clinic: dict[str, int]) -> None:
    consult = make_consult(store, clinic, channel="phone")
    add_note(store, actor=ACTOR, consult_id=consult["id"], kind="note", body="Owner called")
    with pytest.raises(InvalidStateError, match="under way or completed"):
        add_note(store, actor=ACTOR, consult_id=consult["id"], kind="advice", body="Rest")
    consent(store, consult["id"])
    move(store, consult["id"], "in_progress", at=START)
    add_note(store, actor=ACTOR, consult_id=consult["id"], kind="advice", body="Rest")
    move(store, consult["id"], "completed", outcome="Fine", at="2026-03-02T10:20:00Z")
    add_note(store, actor=ACTOR, consult_id=consult["id"], kind="note", body="Addendum")
    notes = list_notes(store, consult["id"])
    assert [note["kind"] for note in notes] == ["note", "advice", "note"]
    assert all(note["author"] == ACTOR for note in notes)
    cancelled = make_consult(store, clinic, starts_at="2026-03-02T12:00:00Z")
    move(store, cancelled["id"], "cancelled", at="2026-03-02T11:00:00Z")
    with pytest.raises(InvalidStateError, match="timeline is closed"):
        add_note(store, actor=ACTOR, consult_id=cancelled["id"], kind="note", body="Late")
    for overrides in ({"kind": "memo"}, {"body": "  "}, {"actor": " "}):
        values = {"actor": ACTOR, "consult_id": consult["id"], "kind": "note", "body": "x"}
        with pytest.raises(ValidationError):
            add_note(store, **{**values, **overrides})
    with pytest.raises(NotFoundError, match="tele consult 999"):
        list_notes(store, 999)


def test_audit_trail(store: Store, clinic: dict[str, int]) -> None:
    consult = ready_consult(store, clinic, channel="phone")
    move(store, consult["id"], "in_progress", at=START)
    add_note(store, actor=ACTOR, consult_id=consult["id"], kind="note", body="Started")
    move(store, consult["id"], "completed", outcome="Fine", at="2026-03-02T10:20:00Z")
    rows = store.connection.execute(
        "SELECT action FROM audit_log WHERE entity = 'tele_consult' ORDER BY id"
    ).fetchall()
    assert [row[0] for row in rows] == ["book", "consent", "status", "note", "status"]


def test_transfer_export_only_and_health_counts(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    consult = ready_consult(store, clinic, channel="phone")
    add_note(store, actor=ACTOR, consult_id=consult["id"], kind="note", body="Booked")
    counts = health_report(store)["counts"]
    assert counts["tele_consults"] == 1 and counts["tele_consents"] == 1
    assert counts["tele_notes"] == 1
    for entity in ("tele_consults", "tele_consents", "tele_notes"):
        out = tmp_path / f"{entity}.json"
        result = export_entity(store, entity=entity, export_format="json", out_path=str(out))
        assert result["rows"] == 1
        assert json.loads(out.read_text(encoding="utf-8"))[0]["id"] == 1
        with pytest.raises(ValidationError, match="not importable"):
            import_entity(store, actor=ACTOR, entity=entity, import_format="json", in_path=str(out))


def test_migration_22_upgrades_a_schema_21_database(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    database_at_schema(path, 21).close()
    with Store(path) as upgraded:
        assert upgraded.schema_version == 22
        assert {"tele_consults", "tele_consents", "tele_notes"} <= table_names(upgraded)
        assert health_report(upgraded)["counts"]["tele_consults"] == 0


def test_telemedicine_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    ok_cli_as(db, ACTOR, "init")
    ok_cli_as(db, ACTOR, "owner", "add", "--name", "Ada", "--email", "ada@example.com")
    ok_cli_as(
        db, ACTOR, "animal", "add", "--owner-id", "1", "--name", "Biscuit", "--species", "dog"
    )
    ok_cli_as(db, ACTOR, *STAFF_ADD)
    booked = ok_json_as(
        db,
        ACTOR,
        capsys,
        "tele-consult",
        "book",
        "--animal-id",
        "1",
        "--veterinarian-id",
        "1",
        "--channel",
        "video",
        "--starts-at",
        START,
        "--duration-minutes",
        "30",
        "--reason",
        "skin check",
        "--recording",
    )
    assert isinstance(booked, dict) and booked["status"] == "scheduled"
    # No consent yet: a negative answer, exit 1.
    assert run_cli_as(db, ACTOR, "tele-consult", "start", "1", "--meeting-ref", "m") == 1
    capsys.readouterr()
    # Unusable input: exit 2.
    assert (
        run_cli_as(
            db,
            ACTOR,
            "tele-consult",
            "book",
            "--animal-id",
            "1",
            "--veterinarian-id",
            "1",
            "--channel",
            "video",
            "--starts-at",
            START,
            "--duration-minutes",
            "2",
            "--reason",
            "too short",
        )
        == 2
    )
    capsys.readouterr()
    for consent_type in ("treatment", "recording"):
        ok_cli_as(
            db,
            ACTOR,
            "tele-consult",
            "consent",
            "1",
            "--type",
            consent_type,
            "--status",
            "granted",
            "--method",
            "electronic",
        )
    shown = ok_json_as(db, ACTOR, capsys, "tele-consult", "show", "1")
    assert isinstance(shown, dict) and shown["status"] == "ready"
    ok_cli_as(db, ACTOR, "tele-consult", "start", "1", "--meeting-ref", "meet-1", "--at", START)
    ok_cli_as(
        db, ACTOR, "tele-consult", "note", "1", "--kind", "advice", "--body", "Keep the cone on"
    )
    ok_cli_as(
        db,
        ACTOR,
        "tele-consult",
        "complete",
        "1",
        "--outcome",
        "Improving",
        "--follow-up-required",
        "--at",
        "2026-03-02T10:20:00Z",
    )
    listed = ok_json_as(db, ACTOR, capsys, "tele-consult", "list", "--status", "completed")
    assert isinstance(listed, list) and listed[0]["outcome"] == "Improving"
    consents = ok_json_as(db, ACTOR, capsys, "tele-consult", "consents", "1")
    assert isinstance(consents, list) and len(consents) == 2
    notes = ok_json_as(db, ACTOR, capsys, "tele-consult", "notes", "1")
    assert isinstance(notes, list) and notes[0]["kind"] == "advice"
    assert run_cli_as(db, ACTOR, "tele-consult", "show", "999") == 1
