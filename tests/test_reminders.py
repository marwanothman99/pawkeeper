"""Reminder generation is idempotent; outcomes are recorded honestly."""

from __future__ import annotations

from pathlib import Path

import pytest

from pawkeeper.audit import list_audit_log
from pawkeeper.cli import main
from pawkeeper.errors import InvalidStateError
from pawkeeper.reminders import generate_reminders, list_reminders, mark_reminder
from pawkeeper.results_operations import AuditEntry, Reminder, ReminderGeneration
from pawkeeper.scheduling import book_appointment
from pawkeeper.store import Store
from tests.conftest import ACTOR


def test_generate_collects_appointments_once(store: Store, clinic: dict[str, int]) -> None:
    book_appointment(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=clinic["veterinarian_id"],
        room_id=clinic["room_id"],
        starts_at="2026-01-06T10:00:00Z",
        duration_minutes=30,
        reason="check",
    )
    first = generate_reminders(store, actor=ACTOR, on_date="2026-01-05", within_days=7)
    assert set(first) == set(ReminderGeneration.__annotations__)
    assert first["created"] == 1
    second = generate_reminders(store, actor=ACTOR, on_date="2026-01-05", within_days=7)
    assert second == {"created": 0, "already_existing": 1, "on": "2026-01-05", "within_days": 7}
    pending = list_reminders(store)
    assert set(pending[0]) == set(Reminder.__annotations__)
    assert set(list_audit_log(store)[0]) == set(AuditEntry.__annotations__)
    assert pending[0]["kind"] == "appointment"
    assert pending[0]["owner_email"] == "ada@example.com"
    failed = mark_reminder(
        store,
        actor=ACTOR,
        reminder_id=int(pending[0]["id"]),
        outcome="failed",
        error="mailbox full",
    )
    assert failed["status"] == "failed" and failed["attempts"] == 1
    sent = mark_reminder(store, actor=ACTOR, reminder_id=int(pending[0]["id"]), outcome="sent")
    assert sent["status"] == "sent" and sent["attempts"] == 2
    assert list_reminders(store) == []
    with pytest.raises(InvalidStateError, match="final"):
        mark_reminder(store, actor=ACTOR, reminder_id=int(pending[0]["id"]), outcome="sent")


def test_generate_collects_invoice_and_abnormal_lab(store: Store, clinic: dict[str, int]) -> None:
    from pawkeeper import lab
    from pawkeeper.billing import add_invoice_line, create_invoice, issue_invoice

    invoice = create_invoice(store, actor=ACTOR, owner_id=clinic["owner_id"])
    add_invoice_line(
        store,
        actor=ACTOR,
        invoice_id=int(invoice["id"]),
        description="consult",
        unit_price="10.00",
    )
    issue_invoice(store, actor="cashier", invoice_id=int(invoice["id"]))
    order = lab.order_lab_test(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        test_name="panel",
        sample_type="blood",
        ordered_by=clinic["veterinarian_id"],
    )
    lab.collect_lab_sample(store, actor=ACTOR, order_id=int(order["id"]))
    lab.add_lab_result(
        store,
        actor=ACTOR,
        order_id=int(order["id"]),
        analyte="glucose",
        value="9.1",
        resulted_by=clinic["nurse_id"],
        numeric_value=9.1,
        reference_low=3.5,
        reference_high=6.0,
        resulted_at="2026-01-05T12:00:00Z",
    )
    result = generate_reminders(store, actor=ACTOR, on_date="2026-01-05")
    kinds = {row["kind"] for row in list_reminders(store)}
    assert result["created"] == 2
    assert kinds == {"invoice", "lab_abnormal"}


def test_reminder_flow_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"

    def run(*argv: str) -> int:
        return main(["--db", str(db), "--actor", "reception", *argv])

    assert run("init") == 0
    assert run("reminder", "generate", "--on", "2026-01-05") == 0
    assert run("reminder", "list") == 0
    out = capsys.readouterr().out
    assert "created=0" in out


def test_reminder_validation_refusals(store: Store) -> None:
    from pawkeeper.errors import NotFoundError, ValidationError

    with pytest.raises(ValidationError, match="within days"):
        generate_reminders(store, actor=ACTOR, on_date="2026-01-05", within_days=91)
    with pytest.raises(ValidationError, match="status must be"):
        list_reminders(store, status="queued")
    with pytest.raises(ValidationError, match="limit must be positive"):
        list_reminders(store, limit=0)
    with pytest.raises(ValidationError, match="outcome must be"):
        mark_reminder(store, actor=ACTOR, reminder_id=1, outcome="delivered")
    with pytest.raises(ValidationError, match="needs the sender error"):
        mark_reminder(store, actor=ACTOR, reminder_id=1, outcome="failed")
    with pytest.raises(NotFoundError, match="does not exist"):
        mark_reminder(store, actor=ACTOR, reminder_id=999, outcome="sent")
