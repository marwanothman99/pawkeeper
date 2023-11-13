"""Insurance through the real CLI: text, JSON, exit codes, strict roles."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vetora.cli import main


def cli(db: Path, actor: str, *argv: str) -> int:
    return main(["--db", str(db), "--actor", actor, *argv])


def seed_clinic(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli(db, "reception", "init") == 0
    assert cli(db, "reception", "owner", "add", "--name", "Ada", "--email", "ada@example.com") == 0
    assert (
        cli(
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
        )
        == 0
    )
    assert (
        cli(
            db,
            "reception",
            "invoice",
            "create",
            "--owner-id",
            "1",
        )
        == 0
    )
    assert (
        cli(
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
        == 0
    )
    assert cli(db, "manager", "invoice", "issue", "1") == 0
    capsys.readouterr()


def test_insurance_flow_text_json_and_exits(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "clinic.db"
    seed_clinic(db, capsys)
    assert cli(db, "manager", "insurer", "add", "--name", "PetCover") == 0
    assert "name=PetCover" in capsys.readouterr().out
    assert (
        cli(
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
        == 0
    )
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
        assert (
            cli(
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
            == 0
        )
    capsys.readouterr()
    assert (
        cli(db, "reception", "claim", "submit", "1", "--submitted-at", "2026-03-03T09:00:00Z") == 0
    )
    assert "status=submitted" in capsys.readouterr().out
    assert cli(db, "manager", "claim", "review", "1") == 0
    capsys.readouterr()
    # Bad money is exit 2; over-approval is exit 2 validation too.
    assert cli(db, "manager", "claim", "decide", "1", "--approved", "63.005") == 2
    capsys.readouterr()
    assert cli(db, "manager", "claim", "decide", "1", "--approved", "631.00") == 2
    assert "exceeds the eligible" in capsys.readouterr().err
    assert (
        cli(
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
        == 0
    )
    capsys.readouterr()
    assert (
        cli(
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
        == 0
    )
    assert "status=paid" in capsys.readouterr().out
    assert cli(db, "manager", "claim", "close", "1") == 0
    capsys.readouterr()
    assert main(["--db", str(db), "--json", "claim", "insurer-summary"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary[0]["approval_rate_bps"] == 10000
    assert summary[0]["avg_days_to_decision"] == 10.0
    assert cli(db, "reception", "claim", "ageing", "--on", "2026-04-01") == 0
    assert "open_claims=0" in capsys.readouterr().out
    assert cli(db, "reception", "policy", "list", "--status", "active") == 0
    assert "policy_number=PC-100" in capsys.readouterr().out
    assert cli(db, "reception", "claim", "show", "999") == 1
    assert "not_found" in capsys.readouterr().err


def test_strict_mode_roles_for_insurance(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "clinic.db"
    seed_clinic(db, capsys)
    assert cli(db, "root", "actor", "add", "--name", "root", "--role", "admin") == 0
    assert cli(db, "root", "actor", "add", "--name", "reception", "--role", "receptionist") == 0
    assert cli(db, "root", "settings", "strict-actor", "--on") == 0
    capsys.readouterr()
    # Insurer/policy administration is manager-only in strict mode.
    assert cli(db, "reception", "insurer", "add", "--name", "PetCover") == 1
    assert "permission_denied" in capsys.readouterr().err
    assert cli(db, "root", "insurer", "add", "--name", "PetCover") == 0
    capsys.readouterr()
    # Reads stay open to anyone.
    assert cli(db, "mallory", "insurer", "list") == 0
    assert cli(db, "mallory", "claim", "ageing", "--on", "2026-04-01") == 0
    capsys.readouterr()
