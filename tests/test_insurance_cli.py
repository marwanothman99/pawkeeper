"""Insurance through the real CLI: text, JSON, exit codes, strict roles."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vetora.cli import main


def cli(db: Path, actor: str, *argv: str) -> int:
    return main(["--db", str(db), "--actor", actor, *argv])


def ok(db: Path, actor: str, *argv: str) -> None:
    assert cli(db, actor, *argv) == 0, argv


def ok_json(db: Path, actor: str, capsys: pytest.CaptureFixture[str], *argv: str) -> object:
    assert main(["--db", str(db), "--actor", actor, "--json", *argv]) == 0
    return json.loads(capsys.readouterr().out)


def seed_clinic(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    ok(db, "reception", "init")
    ok(db, "reception", "owner", "add", "--name", "Ada", "--email", "ada@example.com")
    ok(db, "reception", "animal", "add", "--owner-id", "1", "--name", "Biscuit", "--species", "dog")
    ok(db, "reception", "invoice", "create", "--owner-id", "1")
    ok(
        db,
        "reception",
        "invoice",
        "add-line",
        "1",
        "--description",
        "Surgery",
        "--unit-price",
        "1000.00",
    )
    ok(db, "manager", "invoice", "issue", "1")
    capsys.readouterr()


def add_policy(db: Path) -> None:
    ok(db, "manager", "insurer", "add", "--name", "PetCover")
    ok(
        db,
        "manager",
        "policy",
        "add",
        "--insurer-id",
        "1",
        "--animal-id",
        "1",
        "--policy-number",
        "PC-100",
        "--coverage-percent",
        "80",
        "--annual-limit",
        "5000.00",
        "--deductible",
        "100.00",
        "--excess",
        "25.00",
        "--copay-percent",
        "10",
        "--starts-on",
        "2026-01-01",
        "--ends-on",
        "2026-12-31",
        "--exclusion-text",
        "dental",
    )


def test_insurance_flow_text_json_and_exits(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "clinic.db"
    seed_clinic(db, capsys)
    add_policy(db)
    capsys.readouterr()
    assert (
        main(
            [
                "--db",
                str(db),
                "--actor",
                "reception",
                "--json",
                "claim",
                "create",
                "--policy-id",
                "1",
                "--invoice-id",
                "1",
                "--incident-on",
                "2026-03-01",
                "--description",
                "limp",
                "--requires-lab",
            ]
        )
        == 0
    )
    created = json.loads(capsys.readouterr().out)
    assert created["claim"]["eligible"] == "630.00"
    assert created["checklist"]["missing"] == ["invoice", "clinical_notes", "lab_results"]
    # Checklist gate: exit 1 with the missing kinds named.
    assert cli(db, "reception", "claim", "submit", "1") == 1
    assert "missing document" in capsys.readouterr().err
    for kind in ("invoice", "clinical_notes", "lab_results"):
        ok(
            db,
            "reception",
            "claim",
            "document",
            "1",
            "--kind",
            kind,
            "--reference",
            f"{kind}-1",
            "--received-on",
            "2026-03-02",
        )
    capsys.readouterr()
    ok(db, "reception", "claim", "submit", "1", "--submitted-at", "2026-03-03T09:00:00Z")
    assert "status=submitted" in capsys.readouterr().out
    ok(db, "manager", "claim", "review", "1")
    capsys.readouterr()
    # Bad money and over-approval are exit 2 validation.
    assert cli(db, "manager", "claim", "decide", "1", "--approved", "63.005") == 2
    capsys.readouterr()
    assert cli(db, "manager", "claim", "decide", "1", "--approved", "631.00") == 2
    assert "exceeds the eligible" in capsys.readouterr().err
    ok(
        db,
        "manager",
        "claim",
        "decide",
        "1",
        "--approved",
        "630.00",
        "--decided-at",
        "2026-03-13T09:00:00Z",
    )
    capsys.readouterr()
    ok(
        db,
        "cashier",
        "claim",
        "payout",
        "1",
        "--invoice-id",
        "1",
        "--amount",
        "630.00",
        "--reference",
        "ins-1",
        "--paid-at",
        "2026-03-20T09:00:00Z",
    )
    assert "status=paid" in capsys.readouterr().out
    ok(db, "manager", "claim", "close", "1")
    capsys.readouterr()
    summary = ok_json(db, "reception", capsys, "claim", "insurer-summary")
    assert summary[0]["approval_rate_bps"] == 10000
    assert summary[0]["avg_days_to_decision"] == 10.0
    ok(db, "reception", "claim", "ageing", "--on", "2026-04-01")
    assert "open_claims=0" in capsys.readouterr().out
    ok(db, "reception", "policy", "list", "--status", "active")
    assert "policy_number=PC-100" in capsys.readouterr().out
    assert cli(db, "reception", "claim", "show", "999") == 1
    assert "not_found" in capsys.readouterr().err


def test_strict_mode_roles_for_insurance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "clinic.db"
    seed_clinic(db, capsys)
    ok(db, "root", "actor", "add", "--name", "root", "--role", "admin")
    ok(db, "root", "actor", "add", "--name", "reception", "--role", "receptionist")
    ok(db, "root", "settings", "strict-actor", "--on")
    capsys.readouterr()
    # Insurer/policy administration is manager-only in strict mode.
    assert cli(db, "reception", "insurer", "add", "--name", "PetCover") == 1
    assert "permission_denied" in capsys.readouterr().err
    ok(db, "root", "insurer", "add", "--name", "PetCover")
    capsys.readouterr()
    # Reads stay open to anyone.
    ok(db, "mallory", "insurer", "list")
    ok(db, "mallory", "claim", "ageing", "--on", "2026-04-01")
    capsys.readouterr()


def test_insurer_and_policy_admin_commands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "clinic.db"
    seed_clinic(db, capsys)
    add_policy(db)
    capsys.readouterr()
    ok(db, "reception", "insurer", "show", "1")
    assert "name=PetCover" in capsys.readouterr().out
    ok(db, "reception", "policy", "show", "1")
    assert "policy_number=PC-100" in capsys.readouterr().out
    ok(db, "manager", "policy", "exclusion-add", "1", "--kind", "text", "--pattern", "skin")
    capsys.readouterr()
    for argv, shown in (
        (("policy", "lapse", "1", "--reason", "unpaid"), "status=lapsed"),
        (("policy", "activate", "1"), "status=active"),
        (("policy", "cancel", "1", "--reason", "sold"), "status=cancelled"),
    ):
        ok(db, "manager", *argv)
        assert shown in capsys.readouterr().out
    ok(db, "reception", "claim", "list")
    assert "(none)" in capsys.readouterr().out
    ok(db, "manager", "insurer", "deactivate", "1")
    assert "active=False" in capsys.readouterr().out
