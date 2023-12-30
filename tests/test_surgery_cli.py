"""Surgery through the real CLI, plus migration/report/transfer integration."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from vetora.cli import main
from vetora.migrations import MIGRATIONS
from vetora.store import Store


def cli(db: Path, actor: str, *argv: str) -> int:
    return main(["--db", str(db), "--actor", actor, *argv])


def ok(db: Path, actor: str, *argv: str) -> None:
    assert cli(db, actor, *argv) == 0, argv


def ok_json(db: Path, actor: str, capsys: pytest.CaptureFixture[str], *argv: str) -> object:
    capsys.readouterr()
    assert main(["--db", str(db), "--actor", actor, "--json", *argv]) == 0
    return json.loads(capsys.readouterr().out)


def seed(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ok(db, "reception", "init")
    ok(db, "reception", "owner", "add", "--name", "Ada", "--email", "ada@example.com")
    ok(
        db,
        "reception",
        "animal",
        "add",
        "--owner-id",
        "1",
        "--name",
        "Biscuit",
        "--species",
        "dog",
        "--weight-grams",
        "8200",
    )
    ok(
        db,
        "reception",
        "staff",
        "add",
        "--name",
        "Grace",
        "--role",
        "veterinarian",
        "--email",
        "grace@example.com",
    )
    ok(
        db,
        "reception",
        "staff",
        "add",
        "--name",
        "Alan",
        "--role",
        "nurse",
        "--email",
        "alan@example.com",
    )
    ok(db, "reception", "room", "add", "--name", "Theatre 1", "--kind", "surgery")
    ok(db, "reception", "room", "add", "--name", "Consult 1", "--kind", "consult")
    ok(
        db,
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
    ok(
        db,
        "manager",
        "procedure",
        "add",
        "--code",
        "SPAY",
        "--name",
        "Spay",
        "--typical-duration-minutes",
        "60",
        "--price-code",
        "SPAY-FEE",
    )
    ok(
        db,
        "reception",
        "medicine",
        "add",
        "--sku",
        "KET",
        "--name",
        "Ketamine",
        "--unit",
        "vials",
        "--controlled",
    )
    ok(
        db,
        "reception",
        "medicine",
        "receive",
        "--sku",
        "KET",
        "--lot",
        "L1",
        "--expires-on",
        "2027-12-01",
        "--quantity",
        "5",
        "--witness",
        "wanda",
    )
    capsys.readouterr()


def test_surgery_end_to_end_text_json_and_exit_codes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "clinic.db"
    seed(db, capsys)
    case = ok_json(
        db,
        "reception",
        capsys,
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
    assert isinstance(case, dict) and case["status"] == "scheduled"
    assert case["checklist_missing"] == ["fasting", "consent", "bloodwork"]
    # Conflict and not-found are exit 1; bad input is exit 2.
    assert (
        cli(
            db,
            "reception",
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
            "2026-02-01T09:30:00Z",
        )
        == 1
    )
    assert cli(db, "reception", "surgery", "show", "99") == 1
    assert (
        cli(
            db,
            "reception",
            "surgery",
            "schedule",
            "--animal-id",
            "1",
            "--procedure-code",
            "SPAY",
            "--surgeon-id",
            "1",
            "--anaesthetist-id",
            "1",
            "--theatre-room-id",
            "1",
            "--starts-at",
            "2026-02-02T09:00:00Z",
        )
        == 2
    )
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
    capsys.readouterr()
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
        "surgery",
        "vitals",
        "1",
        "--recorded-at",
        "2026-02-01T09:20:00Z",
        "--heart-rate-bpm",
        "110",
        "--spo2-percent",
        "98",
        "--temperature-c",
        "38.4",
    )
    assert (
        cli(
            db,
            "alan",
            "surgery",
            "vitals",
            "1",
            "--recorded-at",
            "2026-02-01T09:25:00Z",
            "--spo2-percent",
            "101",
        )
        == 2
    )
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
    db = tmp_path / "clinic.db"
    seed(db, capsys)
    ok(
        db,
        "reception",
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
    capsys.readouterr()
    report = ok_json(
        db, "reception", capsys, "report", "surgery", "--from", "2026-02-01", "--to", "2026-02-01"
    )
    assert isinstance(report, dict)
    assert report["by_status"] == {"scheduled": 1}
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
    capsys.readouterr()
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
    db = tmp_path / "clinic.db"
    seed(db, capsys)
    ok(db, "root", "actor", "add", "--name", "root", "--role", "admin")
    ok(db, "root", "actor", "add", "--name", "reception", "--role", "receptionist")
    ok(db, "root", "actor", "add", "--name", "alan", "--role", "nurse")
    ok(db, "root", "actor", "add", "--name", "manager", "--role", "manager")
    ok(db, "root", "settings", "strict-actor", "--on")
    capsys.readouterr()
    # Catalogue changes are manager work; administering is clinical work.
    assert (
        cli(
            db,
            "alan",
            "procedure",
            "add",
            "--code",
            "DENTAL",
            "--name",
            "Dental",
            "--typical-duration-minutes",
            "45",
        )
        == 1
    )
    assert cli(db, "reception", "surgery", "administer-drug", "1") == 1
    capsys.readouterr()
    ok(
        db,
        "manager",
        "procedure",
        "add",
        "--code",
        "DENTAL",
        "--name",
        "Dental",
        "--typical-duration-minutes",
        "45",
    )


def test_upgrade_from_schema_17_preserves_live_data(tmp_path: Path) -> None:
    # Raw seeding simulates a database written by the 0.19.0 build:
    # schema 17 with a live invoice and reminder that migration 18's
    # reminder rebuild and new columns must carry across untouched.
    path = tmp_path / "old.db"
    connection = sqlite3.connect(path)
    # Same rebuild pragmas Store applies around each migration.
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.execute("PRAGMA legacy_alter_table = ON")
    for version, script in MIGRATIONS:
        if version > 17:
            break
        connection.executescript(script)
        connection.execute(f"PRAGMA user_version = {version}")
    stamp = "2026-01-01T00:00:00Z"
    connection.execute(
        "INSERT INTO owners (id, full_name, email, created_at)"
        " VALUES (1, 'Ada', 'ada@example.com', ?)",
        (stamp,),
    )
    connection.execute(
        "INSERT INTO invoices (id, owner_id, status, created_by, created_at)"
        " VALUES (1, 1, 'issued', 'reception', ?)",
        (stamp,),
    )
    connection.execute(
        "INSERT INTO reminders (id, kind, entity, entity_id, owner_id, due_at, message,"
        " dedupe_key, created_at) VALUES (1, 'invoice', 'invoice', 1, 1, ?,"
        " 'Invoice 1 has an outstanding balance', 'invoice:1:2026-01-01', ?)",
        (stamp, stamp),
    )
    connection.commit()
    connection.close()
    with Store(path) as store:
        assert store.schema_version == 18
        invoice = store.connection.execute(
            "SELECT status, surgery_case_id FROM invoices WHERE id = 1"
        ).fetchone()
        assert tuple(invoice) == ("issued", None)
        reminder = store.connection.execute(
            "SELECT kind, message FROM reminders WHERE id = 1"
        ).fetchone()
        assert reminder[0] == "invoice"
        tables = {
            row[0]
            for row in store.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert {
            "surgery_procedures",
            "surgery_cases",
            "anaesthesia_drugs",
            "surgery_vitals",
            "surgery_complications",
        } <= tables
        # The widened CHECK accepts the surgery reminder kinds.
        store.connection.execute(
            "INSERT INTO reminders (kind, entity, entity_id, owner_id, due_at, message,"
            " dedupe_key, created_at) VALUES ('surgery', 'surgery_case', 1, 1, ?,"
            " 'Surgery soon', 'surgery:1:2026-01-01', ?)",
            (stamp, stamp),
        )
