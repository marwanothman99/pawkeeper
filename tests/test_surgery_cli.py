"""Surgery through the real CLI, plus migration/report/transfer integration."""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

import pytest

from pawkeeper.store import Store
from tests.conftest import database_at_schema, seed_legacy_invoice_reminder, table_names
from tests.conftest import ok_cli_as as ok
from tests.conftest import ok_json_as as ok_json
from tests.conftest import run_cli_as as cli

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="shlex.split corrupts Windows paths"
)

SCHEDULE = (
    "surgery",
    "schedule",
    "--animal-id",
    "1",
    "--procedure-code",
    "SPAY",
    "--surgeon-id",
    "1",
    "--anaesthetist-id",
    "2",
    "--theatre-room-id",
    "1",
    "--starts-at",
    "2026-02-01T09:00:00Z",
)


def seed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Path:
    db = tmp_path / "clinic.db"
    steps = [
        ("reception", "init"),
        ("reception", "owner add --name Ada --email ada@example.com"),
        ("reception", "animal add --owner-id 1 --name Biscuit --species dog --weight-grams 8200"),
        ("reception", "staff add --name Grace --role veterinarian --email grace@example.com"),
        ("reception", "staff add --name Alan --role nurse --email alan@example.com"),
        ("reception", "room add --name 'Theatre 1' --kind surgery"),
        ("reception", "room add --name 'Consult 1' --kind consult"),
        ("manager", "price add --code SPAY-FEE --name Spay --unit-price 450.00"),
        (
            "manager",
            "procedure add --code SPAY --name Spay"
            " --typical-duration-minutes 60 --price-code SPAY-FEE",
        ),
        ("reception", "medicine add --sku KET --name Ketamine --unit vials --controlled"),
        (
            "reception",
            "medicine receive --sku KET --lot L1 --expires-on 2027-12-01"
            " --quantity 5 --witness wanda",
        ),
    ]
    for actor, argv in steps:
        ok(db, actor, *shlex.split(argv))
    capsys.readouterr()
    return db


def test_surgery_end_to_end_text_json_and_exit_codes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = seed(tmp_path, capsys)
    case = ok_json(db, "reception", capsys, *SCHEDULE)
    assert isinstance(case, dict) and case["status"] == "scheduled"
    assert case["checklist_missing"] == ["fasting", "consent", "bloodwork"]
    # Conflict and not-found are exit 1; bad input is exit 2.
    clash = SCHEDULE[:-1] + ("2026-02-01T09:30:00Z",)
    assert cli(db, "reception", *clash) == 1
    assert cli(db, "reception", "surgery", "show", "99") == 1
    same_person = tuple("1" if part == "2" else part for part in SCHEDULE)
    assert cli(db, "reception", *same_person) == 2
    capsys.readouterr()
    ok(db, "reception", "surgery", "admit", "1")
    assert cli(db, "reception", "surgery", "anaesthetise", "1") == 1
    assert "checklist incomplete" in capsys.readouterr().err
    ok(
        db,
        "reception",
        "surgery",
        "checklist",
        "1",
        "--fasting-confirmed",
        "--consent-signed",
        "--bloodwork-done",
    )
    drug = ok_json(
        db,
        "alan",
        capsys,
        "surgery",
        "plan-drug",
        "1",
        "--sku",
        "KET",
        "--dose-mg-per-kg",
        "5.5",
        "--concentration-mg-per-ml",
        "100",
    )
    assert isinstance(drug, dict) and drug["planned_dose_mg"] == "45.1"
    # Controlled administration without a witness is unusable input.
    assert cli(db, "alan", "surgery", "administer-drug", "1") == 2
    capsys.readouterr()
    ok(
        db,
        "alan",
        "surgery",
        "administer-drug",
        "1",
        "--witness",
        "grace",
        "--administered-at",
        "2026-02-01T09:05:00Z",
    )
    ok(db, "reception", "surgery", "anaesthetise", "1")
    ok(db, "reception", "surgery", "start", "1")
    ok(
        db,
        "alan",
        *"surgery vitals 1 --recorded-at 2026-02-01T09:20:00Z"
        " --heart-rate-bpm 110 --spo2-percent 98 --temperature-c 38.4".split(),
    )
    bad_vitals = "surgery vitals 1 --recorded-at 2026-02-01T09:25:00Z --spo2-percent 101"
    assert cli(db, "alan", *bad_vitals.split()) == 2
    capsys.readouterr()
    trend = ok_json(db, "reception", capsys, "surgery", "vitals-trend", "1")
    assert isinstance(trend, dict) and trend["heart_rate_bpm"]["latest"] == 110  # type: ignore[index]
    ok(db, "reception", "surgery", "recovery", "1")
    discharged = ok_json(
        db,
        "reception",
        capsys,
        "surgery",
        "discharge",
        "1",
        "--instructions",
        "rest",
        "--follow-up-at",
        "2026-02-08T09:00:00Z",
        "--follow-up-room-id",
        "2",
    )
    assert isinstance(discharged, dict) and discharged["status"] == "discharged"
    assert discharged["follow_up_appointment_id"] == 1
    record = ok_json(db, "reception", capsys, "surgery", "show", "1")
    assert isinstance(record, dict) and record["drugs"][0]["status"] == "administered"  # type: ignore[index]
    # The administered drug has no price code, so billing refuses loudly.
    assert cli(db, "reception", "invoice", "from-surgery", "--case-id", "1") == 1
    assert "without a price code" in capsys.readouterr().err
    listing = ok_json(db, "reception", capsys, "surgery", "list", "--status", "discharged")
    assert isinstance(listing, list) and len(listing) == 1
    assert cli(db, "reception", "procedure", "list") == 0
    assert "code=SPAY" in capsys.readouterr().out


def test_surgery_reporting_transfer_health_and_reminders(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = seed(tmp_path, capsys)
    ok(db, "reception", *SCHEDULE)
    report = ok_json(
        db, "reception", capsys, "report", "surgery", "--from", "2026-02-01", "--to", "2026-02-01"
    )
    assert isinstance(report, dict) and report["by_status"] == {"scheduled": 1}
    assert report["by_procedure"][0]["procedure_code"] == "SPAY"  # type: ignore[index]
    theatre = report["by_theatre"][0]  # type: ignore[index]
    assert theatre["booked_minutes"] == 60
    assert theatre["utilisation_bps"] == 60 * 10000 // 1440
    summary = ok_json(db, "reception", capsys, "report", "summary", "--date", "2026-02-01")
    assert isinstance(summary, dict)
    assert summary["surgery_cases_by_status"] == {"scheduled": 1}
    generated = ok_json(
        db, "reception", capsys, "reminder", "generate", "--on", "2026-01-30", "--within-days", "7"
    )
    assert isinstance(generated, dict) and generated["created"] >= 1
    reminders = ok_json(db, "reception", capsys, "reminder", "list")
    assert isinstance(reminders, list)
    assert any(row["kind"] == "surgery" for row in reminders)  # type: ignore[union-attr]
    health = ok_json(db, "reception", capsys, "health")
    assert isinstance(health, dict) and health["counts"]["surgery_cases"] == 1  # type: ignore[index]
    exported = tmp_path / "cases.json"
    ok(db, "manager", "export", "surgery_cases", "--format", "json", "--out", str(exported))
    rows = json.loads(exported.read_text())
    assert rows[0]["status"] == "scheduled" and rows[0]["branch_id"] == 1
    procedures = tmp_path / "procedures.json"
    ok(db, "manager", "export", "surgery_procedures", "--format", "json", "--out", str(procedures))
    other = tmp_path / "other.db"
    ok(other, "reception", "init")
    ok(
        other,
        "manager",
        "price",
        "add",
        "--code",
        "SPAY-FEE",
        "--name",
        "Spay",
        "--unit-price",
        "450.00",
    )
    imported = ok_json(
        other,
        "manager",
        capsys,
        "import",
        "surgery_procedures",
        "--format",
        "json",
        "--in",
        str(procedures),
    )
    assert isinstance(imported, dict) and imported["imported"] == 1


def test_strict_roles_for_procedure_and_administer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = seed(tmp_path, capsys)
    for name, role in (
        ("root", "admin"),
        ("reception", "receptionist"),
        ("alan", "nurse"),
        ("manager", "manager"),
    ):
        ok(db, "root", "actor", "add", "--name", name, "--role", role)
    ok(db, "root", "settings", "strict-actor", "--on")
    capsys.readouterr()
    # Catalogue changes are manager work; administering is clinical work.
    dental = "procedure add --code DENTAL --name Dental --typical-duration-minutes 45"
    assert cli(db, "alan", *dental.split()) == 1
    assert cli(db, "reception", "surgery", "administer-drug", "1") == 1
    capsys.readouterr()
    ok(db, "manager", *dental.split())


def test_upgrade_from_schema_17_preserves_live_data(tmp_path: Path) -> None:
    # Raw seeding simulates a database written by the 0.19.0 build:
    # schema 17 with a live invoice and reminder that migration 18's
    # reminder rebuild and new columns must carry across untouched.
    path = tmp_path / "old.db"
    connection = database_at_schema(path, 17)
    stamp = "2026-01-01T00:00:00Z"
    seed_legacy_invoice_reminder(connection, stamp)
    with Store(path) as store:
        assert store.schema_version == 46
        invoice = store.connection.execute(
            "SELECT status, surgery_case_id FROM invoices WHERE id = 1"
        ).fetchone()
        assert tuple(invoice) == ("issued", None)
        reminder = store.connection.execute(
            "SELECT kind, message FROM reminders WHERE id = 1"
        ).fetchone()
        assert reminder[0] == "invoice"
        assert {
            "surgery_procedures",
            "surgery_cases",
            "anaesthesia_drugs",
            "surgery_vitals",
            "surgery_complications",
        } <= table_names(store)
        # The widened CHECK accepts the surgery reminder kinds.
        store.connection.execute(
            "INSERT INTO reminders (kind, entity, entity_id, owner_id, due_at, message,"
            " dedupe_key, created_at) VALUES ('surgery', 'surgery_case', 1, 1, ?,"
            " 'Surgery soon', 'surgery:1:2026-01-01', ?)",
            (stamp, stamp),
        )
