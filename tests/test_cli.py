import json
from pathlib import Path

import pytest
from tests.conftest import STAFF_ADD

from vetora.cli import main


def run_cli(db: Path, *argv: str) -> int:
    if not db.exists() and "init" not in argv:
        assert main(["--db", str(db), "init"]) == 0
    return main(["--db", str(db), "--actor", "reception", *argv])


def test_end_to_end_booking_flow(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    assert run_cli(db, "init") == 0
    assert "schema_version=" in capsys.readouterr().out

    assert run_cli(db, "--json", "owner", "add", "--name", "Ada", "--email", "ada@example.com") == 0
    owner = json.loads(capsys.readouterr().out)
    assert (
        run_cli(
            db,
            "--json",
            "animal",
            "add",
            "--owner-id",
            str(owner["id"]),
            "--name",
            "Biscuit",
            "--species",
            "dog",
        )
        == 0
    )
    animal = json.loads(capsys.readouterr().out)
    assert (
        run_cli(
            db,
            "--json",
            *STAFF_ADD,
        )
        == 0
    )
    vet = json.loads(capsys.readouterr().out)
    assert run_cli(db, "--json", "room", "add", "--name", "Consult 1", "--kind", "consult") == 0
    room = json.loads(capsys.readouterr().out)

    booking = [
        "--json",
        "appointment",
        "book",
        "--animal-id",
        str(animal["id"]),
        "--veterinarian-id",
        str(vet["id"]),
        "--room-id",
        str(room["id"]),
        "--starts-at",
        "2026-01-05T10:00:00Z",
        "--reason",
        "annual check",
    ]
    assert run_cli(db, *booking) == 0
    appointment = json.loads(capsys.readouterr().out)
    assert appointment["ends_at"] == "2026-01-05T10:30:00Z"

    # The same slot again is a negative answer: exit 1, typed JSON error.
    assert run_cli(db, *booking) == 1
    error = json.loads(capsys.readouterr().err)
    assert error["error"] == "conflict"

    assert run_cli(db, "appointment", "check-in", str(appointment["id"])) == 0
    assert "status=checked_in" in capsys.readouterr().out
    assert run_cli(db, "appointment", "complete", str(appointment["id"])) == 0
    capsys.readouterr()
    assert run_cli(db, "--json", "appointment", "summary", "--date", "2026-01-05") == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["by_status"] == {"completed": 1}


def test_unusable_input_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    assert main(["--db", str(db), "init"]) == 0
    capsys.readouterr()
    code = main(
        [
            "--db",
            str(db),
            "--json",
            "--actor",
            "reception",
            "owner",
            "add",
            "--name",
            "Ada",
            "--email",
            "not-an-email",
        ]
    )
    assert code == 2
    assert json.loads(capsys.readouterr().err)["error"] == "validation_error"


def test_missing_actor_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    assert main(["--db", str(db), "init"]) == 0
    capsys.readouterr()
    code = main(["--db", str(db), "owner", "add", "--name", "Ada", "--email", "ada@example.com"])
    assert code == 2
    assert "actor" in capsys.readouterr().err


def test_database_file_is_private(tmp_path: Path) -> None:
    db = tmp_path / "clinic.db"
    assert run_cli(db, "init") == 0
    assert db.stat().st_mode & 0o777 == 0o600


def test_clinical_flow_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    run_cli(db, "owner", "add", "--name", "Ada", "--email", "ada@example.com")
    run_cli(db, "animal", "add", "--owner-id", "1", "--name", "Biscuit", "--species", "dog")
    run_cli(
        db,
        *STAFF_ADD,
    )
    capsys.readouterr()
    assert (
        run_cli(
            db,
            "--json",
            "visit",
            "open",
            "--animal-id",
            "1",
            "--veterinarian-id",
            "1",
            "--started-at",
            "2026-01-05T10:05:00Z",
            "--complaint",
            "limping",
        )
        == 0
    )
    visit = json.loads(capsys.readouterr().out)
    assert (
        run_cli(
            db,
            "diagnosis",
            "add",
            "--visit-id",
            str(visit["id"]),
            "--code",
            "M25.5",
            "--description",
            "joint pain",
        )
        == 0
    )
    capsys.readouterr()
    assert (
        run_cli(
            db,
            "--json",
            "vaccination",
            "record",
            "--animal-id",
            "1",
            "--vaccine",
            "rabies",
            "--administered-on",
            "2026-01-05",
            "--interval-days",
            "365",
            "--administered-by",
            "1",
            "--visit-id",
            str(visit["id"]),
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["due_on"] == "2027-01-05"
    assert run_cli(db, "visit", "show", str(visit["id"])) == 0
    shown = capsys.readouterr().out
    assert "M25.5" in shown and "diagnoses:" in shown
    assert (
        run_cli(db, "visit", "close", str(visit["id"]), "--ended-at", "2026-01-05T10:45:00Z") == 0
    )
    capsys.readouterr()
    assert run_cli(db, "--json", "vaccination", "due", "--on-or-before", "2027-01-05") == 0
    assert json.loads(capsys.readouterr().out)[0]["animal_name"] == "Biscuit"


def test_billing_flow_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    run_cli(db, "owner", "add", "--name", "Ada", "--email", "ada@example.com")
    assert (
        run_cli(
            db,
            "price",
            "add",
            "--code",
            "CONSULT",
            "--name",
            "Consultation",
            "--unit-price",
            "45.00",
        )
        == 0
    )
    capsys.readouterr()
    assert run_cli(db, "--json", "invoice", "create", "--owner-id", "1") == 0
    invoice = json.loads(capsys.readouterr().out)
    assert (
        run_cli(
            db,
            "invoice",
            "add-line",
            str(invoice["id"]),
            "--price-code",
            "CONSULT",
            "--quantity",
            "2",
        )
        == 0
    )
    capsys.readouterr()
    # Creator (reception) cannot issue; manager issues; cashier takes payment.
    assert run_cli(db, "invoice", "issue", str(invoice["id"])) == 1
    capsys.readouterr()
    assert (
        main(["--db", str(db), "--actor", "manager", "invoice", "issue", str(invoice["id"])]) == 0
    )
    capsys.readouterr()
    assert (
        main(
            [
                "--db",
                str(db),
                "--actor",
                "cashier",
                "--json",
                "invoice",
                "pay",
                str(invoice["id"]),
                "--amount",
                "90.00",
                "--method",
                "card",
            ]
        )
        == 0
    )
    paid = json.loads(capsys.readouterr().out)
    assert paid["status"] == "paid" and paid["total"] == "90.00"


def test_boarding_flow_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    run_cli(db, "owner", "add", "--name", "Ada", "--email", "ada@example.com")
    run_cli(
        db,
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
    assert run_cli(db, "kennel", "add", "--name", "Ward A", "--capacity", "2") == 0
    capsys.readouterr()
    assert (
        run_cli(
            db,
            "--json",
            "boarding",
            "reserve",
            "--animal-id",
            "1",
            "--kennel-id",
            "1",
            "--starts-at",
            "2026-02-01T09:00:00Z",
            "--ends-at",
            "2026-02-04T09:00:00Z",
            "--feeding-notes",
            "twice daily",
        )
        == 0
    )
    stay = json.loads(capsys.readouterr().out)
    assert run_cli(db, "boarding", "check-in", str(stay["id"])) == 0
    assert "status=checked_in" in capsys.readouterr().out
    assert run_cli(db, "--json", "kennel", "occupancy", "--date", "2026-02-02") == 0
    assert json.loads(capsys.readouterr().out)[0]["animals_present"] == 1


def test_inventory_flow_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    run_cli(db, "owner", "add", "--name", "Ada", "--email", "ada@example.com")
    run_cli(db, "animal", "add", "--owner-id", "1", "--name", "Biscuit", "--species", "dog")
    assert (
        run_cli(
            db,
            "medicine",
            "add",
            "--sku",
            "AMOX",
            "--name",
            "Amoxicillin",
            "--unit",
            "tablets",
            "--reorder-level",
            "10",
        )
        == 0
    )
    assert (
        run_cli(
            db,
            "medicine",
            "receive",
            "--sku",
            "AMOX",
            "--lot",
            "L1",
            "--expires-on",
            "2027-12-01",
            "--quantity",
            "20",
        )
        == 0
    )
    capsys.readouterr()
    assert (
        run_cli(
            db,
            "--json",
            "medicine",
            "dispense",
            "--sku",
            "AMOX",
            "--quantity",
            "5",
            "--animal-id",
            "1",
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result["medicine"]["quantity_on_hand"] == 15
    assert run_cli(db, "--json", "medicine", "list", "--low-stock-only") == 0
    assert json.loads(capsys.readouterr().out) == []


def test_transfer_flow_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    run_cli(db, "owner", "add", "--name", "Ada", "--email", "ada@example.com")
    capsys.readouterr()
    owners = tmp_path / "owners.csv"
    assert run_cli(db, "export", "owners", "--format", "csv", "--out", str(owners)) == 0
    capsys.readouterr()
    other = tmp_path / "other.db"
    assert run_cli(other, "import", "owners", "--format", "csv", "--in", str(owners)) == 0
    capsys.readouterr()
    # Re-importing the same owner is a partial answer: exit 1.
    assert run_cli(other, "--json", "import", "owners", "--format", "csv", "--in", str(owners)) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["failed"] == 1 and result["imported"] == 0
    backup = tmp_path / "backup.db"
    assert run_cli(db, "backup", "--out", str(backup)) == 0
    capsys.readouterr()
    restored = tmp_path / "restored.db"
    assert main(["--db", str(restored), "restore", "--from", str(backup)]) == 0
    capsys.readouterr()
    assert run_cli(restored, "--json", "owner", "list") == 0
    assert json.loads(capsys.readouterr().out)[0]["email"] == "ada@example.com"


def test_reporting_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    run_cli(db, "owner", "add", "--name", "Ada", "--email", "ada@example.com")
    capsys.readouterr()
    assert run_cli(db, "--json", "report", "summary", "--date", "2026-01-05") == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["revenue"] == "0.00"
    assert summary["animals_boarding"] == 0
    assert (
        run_cli(db, "--json", "report", "revenue", "--from", "2026-01-01", "--to", "2026-01-31")
        == 0
    )
    assert json.loads(capsys.readouterr().out)["total_cents"] == 0
    assert run_cli(db, "report", "revenue", "--from", "2026-02-01", "--to", "2026-01-01") == 2
    capsys.readouterr()


def test_missing_database_is_not_created_by_a_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "typo.db"
    code = main(["--db", str(db), "owner", "list"])
    assert code == 2
    assert "does not exist" in capsys.readouterr().err
    assert not db.exists()


def test_dispatch_covers_every_parser_command() -> None:
    import argparse

    from vetora.cli import HANDLERS, build_parser

    parser = build_parser()
    subparsers = [
        action
        for action in parser._actions
        if isinstance(action, argparse._SubParsersAction) and action.dest == "command"
    ]
    commands = set(subparsers[0].choices)
    assert commands == set(HANDLERS) | {"init", "health", "restore"}
