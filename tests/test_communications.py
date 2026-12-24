"""Client communications: preferences, consent gating, log, reports."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from pawkeeper.communication_consent import (
    can_contact,
    list_communication_consents,
    record_communication_consent,
)
from pawkeeper.communication_log import (
    get_communication,
    list_communications,
    mark_communication_delivered,
    mark_communication_failed,
    mark_communication_sent,
    queue_communication,
    record_inbound_communication,
)
from pawkeeper.communication_reports import communication_summary, stale_queued_communications
from pawkeeper.communications import get_owner_preferences, in_quiet_hours, set_owner_preferences
from pawkeeper.errors import InvalidStateError, NotFoundError, ValidationError
from pawkeeper.health import health_report
from pawkeeper.registry import create_owner
from pawkeeper.store import Store
from pawkeeper.transfer import export_entity
from pawkeeper.transfer_import import import_entity
from tests.conftest import (
    ACTOR,
    assert_export_only,
    database_at_schema,
    ok_json_as,
    run_cli_as,
    seeded_cli_db,
    table_names,
)

AT = "2026-01-05T10:00:00Z"


def prefs(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    values = {"actor": ACTOR, "owner_id": clinic["owner_id"], **overrides}
    return set_owner_preferences(store, **values)


def consent(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    values = {
        "actor": ACTOR,
        "owner_id": clinic["owner_id"],
        "purpose": "marketing",
        "status": "granted",
        "method": "written",
        **overrides,
    }
    return record_communication_consent(store, **values)


def check(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    values = {
        "owner_id": clinic["owner_id"],
        "purpose": "appointment",
        "channel": "email",
        "at": AT,
        **overrides,
    }
    return can_contact(store, **values)


def queue(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    values = {
        "actor": ACTOR,
        "owner_id": clinic["owner_id"],
        "animal_id": clinic["animal_id"],
        "channel": "email",
        "purpose": "appointment",
        "subject": "Tomorrow",
        "body": "Biscuit is booked tomorrow at 10:00",
        "at": AT,
        **overrides,
    }
    return queue_communication(store, **values)


def inbound(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    values = {
        "actor": ACTOR,
        "owner_id": clinic["owner_id"],
        "channel": "phone",
        "purpose": "lab",
        "body": "Owner rang for the blood results",
        "at": AT,
        **overrides,
    }
    return record_inbound_communication(store, **values)


def test_preference_defaults_and_merge(store: Store, clinic: dict[str, int]) -> None:
    defaults = get_owner_preferences(store, clinic["owner_id"])
    assert defaults["is_default"] is True
    assert defaults["preferred_channel"] == "email" and defaults["language"] == "en"
    assert defaults["marketing_opt_in"] is False
    assert defaults["appointment_reminders"] is True and defaults["lab_notifications"] is True
    assert defaults["quiet_hours_start"] is None and defaults["updated_by"] is None
    stated = prefs(store, clinic, preferred_channel="sms", language="en-GB")
    assert stated["is_default"] is False and stated["preferred_channel"] == "sms"
    merged = prefs(store, clinic, marketing_opt_in=True)
    assert merged["preferred_channel"] == "sms" and merged["marketing_opt_in"] is True
    assert merged["updated_by"] == ACTOR
    with pytest.raises(NotFoundError, match="owner 999"):
        get_owner_preferences(store, 999)
    for overrides in (
        {"preferred_channel": "pigeon"},
        {"language": "not a tag!"},
        {"marketing_opt_in": "yes"},
        {"actor": " "},
    ):
        with pytest.raises(ValidationError):
            prefs(store, clinic, **overrides)


def test_quiet_hours_validation_and_overnight_math(store: Store, clinic: dict[str, int]) -> None:
    for overrides in (
        {"quiet_hours_start": "22:00"},
        {"quiet_hours_start": "22:00", "quiet_hours_end": "22:00"},
        {"quiet_hours_start": "24:00", "quiet_hours_end": "07:00"},
        {"quiet_hours_start": "9pm", "quiet_hours_end": "07:00"},
        {"quiet_hours_start": "22:00", "quiet_hours_end": "07:00", "clear_quiet_hours": True},
    ):
        with pytest.raises(ValidationError):
            prefs(store, clinic, **overrides)
    stated = prefs(store, clinic, quiet_hours_start="22:00", quiet_hours_end="07:00")
    for hour, expected in ((21, False), (22, True), (23, True), (0, True), (6, True), (7, False)):
        moment = datetime(2026, 1, 5, hour, tzinfo=timezone.utc)
        assert in_quiet_hours(stated, moment) is expected, hour
    late = check(store, clinic, at="2026-01-05T23:30:00Z")
    assert late["allowed"] is True and late["deliverable_now"] is False
    assert late["reason"] == "quiet_hours"
    assert late["scheduled_after"] == "2026-01-06T07:00:00Z"
    early = check(store, clinic, at="2026-01-05T06:30:00Z")
    assert early["scheduled_after"] == "2026-01-05T07:00:00Z"
    prefs(store, clinic, quiet_hours_start="12:00", quiet_hours_end="13:00")
    noon = check(store, clinic, at="2026-01-05T12:30:00Z")
    assert noon["scheduled_after"] == "2026-01-05T13:00:00Z"
    assert check(store, clinic, at="2026-01-05T13:00:00Z")["deliverable_now"] is True
    cleared = prefs(store, clinic, clear_quiet_hours=True)
    assert cleared["quiet_hours_start"] is None and cleared["quiet_hours_end"] is None


def test_consent_latest_wins_and_move_rules(store: Store, clinic: dict[str, int]) -> None:
    consent(store, clinic, status="declined")
    granted = consent(store, clinic)
    assert granted["current"] is True and granted["owner_name"] == "Ada Lovelace"
    history = list_communication_consents(store, clinic["owner_id"], purpose="marketing")
    assert [row["status"] for row in history] == ["declined", "granted"]
    assert [row["current"] for row in history] == [False, True]
    assert len(list_communication_consents(store, clinic["owner_id"])) == 2
    with pytest.raises(InvalidStateError, match="already granted"):
        consent(store, clinic)
    with pytest.raises(InvalidStateError, match="revoke it rather"):
        consent(store, clinic, status="declined")
    consent(store, clinic, status="revoked", method="verbal", notes="rang to withdraw")
    with pytest.raises(InvalidStateError, match="only a granted"):
        consent(store, clinic, purpose="lab", status="revoked")
    for overrides in ({"purpose": "spam"}, {"status": "maybe"}, {"method": "telepathy"}):
        with pytest.raises(ValidationError):
            consent(store, clinic, **overrides)


def test_can_contact_gating_per_purpose(store: Store, clinic: dict[str, int]) -> None:
    assert check(store, clinic)["allowed"] is True
    marketing = check(store, clinic, purpose="marketing")
    assert marketing["allowed"] is False and marketing["reason"] == "marketing_not_opted_in"
    prefs(store, clinic, marketing_opt_in=True)
    marketing = check(store, clinic, purpose="marketing")
    assert marketing["reason"] == "marketing_consent_not_granted"
    assert marketing["consent_status"] is None
    consent(store, clinic)
    assert check(store, clinic, purpose="marketing")["allowed"] is True
    consent(store, clinic, status="revoked")
    assert check(store, clinic, purpose="marketing")["allowed"] is False
    consent(store, clinic, purpose="lab", status="declined")
    lab = check(store, clinic, purpose="lab")
    assert lab["allowed"] is False and lab["reason"] == "lab_consent_declined"
    consent(store, clinic, purpose="lab", status="granted")
    assert check(store, clinic, purpose="lab")["allowed"] is True
    prefs(store, clinic, appointment_reminders=False, lab_notifications=False)
    assert check(store, clinic)["reason"] == "appointment_reminders_off"
    assert check(store, clinic, purpose="lab")["reason"] == "lab_notifications_off"
    assert check(store, clinic, purpose="billing")["allowed"] is True


def test_preferred_channel_none_blocks_except_billing(store: Store, clinic: dict[str, int]) -> None:
    prefs(store, clinic, preferred_channel="none")
    assert check(store, clinic)["reason"] == "preferred_channel_none"
    assert check(store, clinic, purpose="billing")["allowed"] is True
    assert check(store, clinic, channel="none")["reason"] == "channel_none"
    consent(store, clinic, purpose="billing", status="declined")
    billing = check(store, clinic, purpose="billing")
    assert billing["allowed"] is False and billing["reason"] == "billing_consent_declined"
    with pytest.raises(InvalidStateError, match="preferred_channel_none"):
        queue(store, clinic)
    received = inbound(store, clinic)
    assert received["status"] == "received" and received["direction"] == "inbound"


def test_queue_quiet_hours_and_delivery_transitions(store: Store, clinic: dict[str, int]) -> None:
    prefs(store, clinic, quiet_hours_start="22:00", quiet_hours_end="07:00")
    message = queue(store, clinic, at="2026-01-05T23:00:00Z")
    assert message["status"] == "queued"
    assert message["scheduled_after"] == "2026-01-06T07:00:00Z"
    assert message["animal_name"] == "Biscuit"
    with pytest.raises(InvalidStateError, match="quiet hours until"):
        mark_communication_sent(
            store, actor=ACTOR, communication_id=message["id"], at="2026-01-06T06:00:00Z"
        )
    sent = mark_communication_sent(
        store, actor=ACTOR, communication_id=message["id"], at="2026-01-06T07:00:00Z"
    )
    assert sent["status"] == "sent" and sent["sent_at"] == "2026-01-06T07:00:00Z"
    with pytest.raises(ValidationError, match="before the communication was sent"):
        mark_communication_delivered(
            store, actor=ACTOR, communication_id=message["id"], at="2026-01-06T06:59:00Z"
        )
    delivered = mark_communication_delivered(
        store, actor=ACTOR, communication_id=message["id"], at="2026-01-06T07:05:00Z"
    )
    assert delivered["delivered_at"] == "2026-01-06T07:05:00Z"
    for move in (mark_communication_sent, mark_communication_delivered):
        with pytest.raises(InvalidStateError, match="is delivered and cannot become"):
            move(store, actor=ACTOR, communication_id=message["id"])
    with pytest.raises(InvalidStateError, match="is delivered"):
        mark_communication_failed(
            store, actor=ACTOR, communication_id=message["id"], failure_reason="bounced"
        )


def test_failed_requires_reason_and_final_states_hold(store: Store, clinic: dict[str, int]) -> None:
    message = queue(store, clinic)
    with pytest.raises(ValidationError, match="requires a failure reason"):
        mark_communication_failed(
            store, actor=ACTOR, communication_id=message["id"], failure_reason="  "
        )
    failed = mark_communication_failed(
        store, actor=ACTOR, communication_id=message["id"], failure_reason="mailbox full"
    )
    assert failed["status"] == "failed" and failed["failure_reason"] == "mailbox full"
    received = inbound(store, clinic)
    with pytest.raises(InvalidStateError, match="is received"):
        mark_communication_sent(store, actor=ACTOR, communication_id=received["id"])
    with pytest.raises(NotFoundError, match="communication 999"):
        get_communication(store, 999)
    early = queue(store, clinic, at="2026-01-05T11:00:00Z")
    with pytest.raises(ValidationError, match="before the communication was created"):
        mark_communication_sent(
            store, actor=ACTOR, communication_id=early["id"], at="2026-01-05T10:59:00Z"
        )


def test_message_validation_and_owner_animal_match(store: Store, clinic: dict[str, int]) -> None:
    other = create_owner(store, actor=ACTOR, full_name="Bob", email="bob@example.com")
    with pytest.raises(ValidationError, match="belongs to owner"):
        queue(store, clinic, owner_id=other["id"])
    for overrides in (
        {"channel": "pigeon"},
        {"purpose": "spam"},
        {"body": "  "},
        {"body": "x" * 4001},
        {"subject": "x" * 201},
        {"related_entity": "invoice"},
        {"related_id": 3},
        {"related_entity": "invoice", "related_id": 0},
        {"actor": " "},
    ):
        with pytest.raises(ValidationError):
            queue(store, clinic, **overrides)
    with pytest.raises(NotFoundError, match="animal 999"):
        queue(store, clinic, animal_id=999)
    linked = queue(store, clinic, related_entity="invoice", related_id=3)
    assert linked["related_entity"] == "invoice" and linked["related_id"] == 3
    assert [row["id"] for row in list_communications(store, owner_id=clinic["owner_id"])] == [
        linked["id"]
    ]
    assert list_communications(store, status="delivered") == []
    assert len(list_communications(store, direction="outbound", purpose="appointment")) == 1
    with pytest.raises(ValidationError):
        list_communications(store, status="lost")


def test_summary_and_stale_queue(store: Store, clinic: dict[str, int]) -> None:
    old = queue(store, clinic, at="2026-01-01T10:00:00Z")
    billing = queue(store, clinic, purpose="billing", at="2026-01-02T10:00:00Z")
    mark_communication_failed(
        store, actor=ACTOR, communication_id=billing["id"], failure_reason="bounced"
    )
    inbound(store, clinic)
    summary = communication_summary(store, owner_id=clinic["owner_id"])
    assert summary["total"] == 3
    assert summary["by_status"]["queued"] == 1 and summary["by_status"]["failed"] == 1
    assert summary["by_purpose"]["lab"]["received"] == 1
    assert summary["by_purpose"]["marketing"]["queued"] == 0
    assert communication_summary(store)["total"] == 3
    prefs(store, clinic, quiet_hours_start="22:00", quiet_hours_end="07:00")
    deferred = queue(store, clinic, at="2026-01-04T23:00:00Z")
    report = stale_queued_communications(store, older_than_hours=1, as_of="2026-01-05T06:00:00Z")
    assert [row["id"] for row in report["communications"]] == [old["id"]]
    later = stale_queued_communications(store, older_than_hours=1, as_of="2026-01-06T00:00:00Z")
    assert [row["id"] for row in later["communications"]] == [old["id"], deferred["id"]]
    assert later["stale"] == 2
    with pytest.raises(ValidationError):
        stale_queued_communications(store, older_than_hours=0)


def test_transfer_health_and_migration_24(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    prefs(store, clinic, preferred_channel="post", language="cy")
    consent(store, clinic)
    queue(store, clinic)
    counts = health_report(store)["counts"]
    assert counts["owner_preferences"] == 1
    assert counts["communication_consents"] == 1 and counts["communications"] == 1
    out = tmp_path / "prefs.json"
    exported = export_entity(
        store, entity="owner_preferences", export_format="json", out_path=str(out)
    )
    assert exported["rows"] == 1
    assert json.loads(out.read_text(encoding="utf-8"))[0]["preferred_channel"] == "post"
    prefs(store, clinic, preferred_channel="email")
    imported = import_entity(
        store, actor=ACTOR, entity="owner_preferences", import_format="json", in_path=str(out)
    )
    assert imported["imported"] == 1 and imported["failed"] == 0
    assert get_owner_preferences(store, clinic["owner_id"])["preferred_channel"] == "post"
    assert_export_only(store, tmp_path, ("communication_consents", "communications"))
    path = tmp_path / "old.db"
    database_at_schema(path, 23).close()
    with Store(path) as upgraded:
        assert upgraded.schema_version == 46
        tables = {"owner_preferences", "communication_consents", "communications"}
        assert tables <= table_names(upgraded)
        assert health_report(upgraded)["counts"]["communications"] == 0


def test_communications_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = seeded_cli_db(tmp_path)
    shown = ok_json_as(db, ACTOR, capsys, "preference", "show", "--owner-id", "1")
    assert isinstance(shown, dict) and shown["is_default"] is True
    ok_json_as(
        db,
        ACTOR,
        capsys,
        "preference",
        "set",
        "--owner-id",
        "1",
        "--preferred-channel",
        "sms",
        "--marketing-opt-in",
        "--quiet-hours-start",
        "22:00",
        "--quiet-hours-end",
        "07:00",
    )
    marketing_queue = (
        "communication",
        "queue",
        "--owner-id",
        "1",
        "--channel",
        "sms",
        "--purpose",
        "marketing",
        "--at",
        AT,
    )
    blocked = run_cli_as(db, ACTOR, *marketing_queue, "--body", "Offers")
    assert blocked == 1
    assert "marketing_consent_not_granted" in capsys.readouterr().err
    ok_json_as(
        db,
        ACTOR,
        capsys,
        "consent",
        "record",
        "--owner-id",
        "1",
        "--purpose",
        "marketing",
        "--status",
        "granted",
        "--method",
        "electronic",
    )
    decision = ok_json_as(
        db,
        ACTOR,
        capsys,
        "consent",
        "check",
        "--owner-id",
        "1",
        "--purpose",
        "marketing",
        "--channel",
        "sms",
        "--at",
        AT,
    )
    assert isinstance(decision, dict) and decision["allowed"] is True
    queued = ok_json_as(
        db, ACTOR, capsys, *marketing_queue, "--animal-id", "1", "--body", "Dental month"
    )
    assert isinstance(queued, dict) and queued["status"] == "queued"
    ok_json_as(db, ACTOR, capsys, "communication", "mark-sent", "1", "--at", AT)
    ok_json_as(db, ACTOR, capsys, "communication", "mark-delivered", "1", "--at", AT)
    ok_json_as(
        db,
        ACTOR,
        capsys,
        "communication",
        "record-inbound",
        "--owner-id",
        "1",
        "--channel",
        "phone",
        "--purpose",
        "appointment",
        "--body",
        "Running late",
    )
    summary = ok_json_as(db, ACTOR, capsys, "communication", "summary", "--owner-id", "1")
    assert isinstance(summary, dict) and summary["total"] == 2
    stale = ok_json_as(db, ACTOR, capsys, "communication", "stale", "--as-of", AT)
    assert isinstance(stale, dict) and stale["stale"] == 0
    listed = ok_json_as(db, ACTOR, capsys, "communication", "list", "--owner-id", "1")
    assert isinstance(listed, list) and len(listed) == 2
    history = ok_json_as(db, ACTOR, capsys, "consent", "list", "--owner-id", "1")
    assert isinstance(history, list) and history[0]["current"] is True
    one = ok_json_as(db, ACTOR, capsys, "communication", "show", "1")
    assert isinstance(one, dict) and one["status"] == "delivered"
    missing = run_cli_as(db, ACTOR, "communication", "show", "999")
    assert missing == 1
    capsys.readouterr()
    bad = run_cli_as(db, ACTOR, "communication", "mark-failed", "2", "--failure-reason", " ")
    assert bad == 2
