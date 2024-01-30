"""Controlled audit CLI: text, JSON, exit codes and strict-mode roles."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from tests.conftest import ok_cli_as, ok_json_as, run_cli_as

from vetora.cli import main as cli_main

DAY = datetime.now(timezone.utc).date().isoformat()


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    path = tmp_path / "vetora.db"
    ok_cli_as(path, "mgr", "init")
    ok_cli_as(
        path,
        "mgr",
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
    ok_cli_as(
        path,
        "nurse-a",
        "medicine",
        "receive",
        "--sku",
        "KET",
        "--lot",
        "L1",
        "--expires-on",
        "2099-01-01",
        "--quantity",
        "10",
        "--witness",
        "nurse-b",
    )
    return path


def run_json(
    db: Path, actor: str, capsys: pytest.CaptureFixture[str], *argv: str
) -> tuple[int, object]:
    capsys.readouterr()
    code = cli_main(["--db", str(db), "--actor", actor, "--json", *argv])
    return code, json.loads(capsys.readouterr().out)


def test_register_waste_activity_text_and_json(
    db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ok_cli_as(
        db,
        "nurse-a",
        "medicine",
        "adjust",
        "--sku",
        "KET",
        "--lot",
        "L1",
        "--delta",
        "-2",
        "--kind",
        "waste",
        "--reason",
        "broken vial",
        "--witness",
        "nurse-b",
    )
    code, payload = run_json(
        db, "mgr", capsys, "controlled", "register", "--from", DAY, "--to", DAY
    )
    assert code == 0
    assert isinstance(payload, dict)
    assert payload["proofs"][0]["closing_units"] == 8
    assert payload["failed"] == 0
    capsys.readouterr()
    assert run_cli_as(db, "mgr", "controlled", "waste", "--from", DAY, "--to", DAY) == 0
    assert "units_wasted=2" in capsys.readouterr().out
    code, payload = run_json(
        db, "mgr", capsys, "controlled", "activity", "--from", DAY, "--to", DAY
    )
    assert code == 0 and isinstance(payload, dict) and payload["findings"] == []
    code, payload = run_json(
        db, "mgr", capsys, "controlled", "witness-audit", "--from", DAY, "--to", DAY
    )
    assert code == 0 and isinstance(payload, dict) and payload["failed"] == 0
    # Unusable input is exit 2, not a finding.
    assert run_cli_as(db, "mgr", "controlled", "register", "--from", "not-a-date", "--to", DAY) == 2
    assert (
        run_cli_as(db, "mgr", "controlled", "register", "--from", DAY, "--to", DAY, "--sku", "NOPE")
        == 1
    )


def test_findings_exit_one_and_verify_tamper(
    db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "register.json"
    result = ok_json_as(
        db,
        "mgr",
        capsys,
        "controlled",
        "export",
        "--from",
        DAY,
        "--to",
        DAY,
        "--format",
        "json",
        "--out",
        str(out),
    )
    assert isinstance(result, dict) and result["entries"] == 1
    code, payload = run_json(
        db, "mgr", capsys, "controlled", "verify", "--in", str(out), "--format", "json"
    )
    assert code == 0 and isinstance(payload, dict) and payload["valid"] is True
    payload = json.loads(out.read_text(encoding="utf-8"))
    payload["entries"][0]["quantity_delta"] = 9
    out.write_text(json.dumps(payload), encoding="utf-8")
    capsys.readouterr()
    assert run_cli_as(db, "mgr", "controlled", "verify", "--in", str(out), "--format", "json") == 1
    assert "valid=False" in capsys.readouterr().out
    assert (
        run_cli_as(
            db,
            "mgr",
            "controlled",
            "verify",
            "--in",
            str(tmp_path / "missing.json"),
            "--format",
            "json",
        )
        == 2
    )


def test_investigation_and_signoff_flow_with_guard(
    db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    case = ok_json_as(
        db,
        "nurse-a",
        capsys,
        "controlled",
        "investigation-open",
        "--sku",
        "KET",
        "--variance-units",
        "-1",
        "--note",
        "one vial short at handover",
    )
    assert isinstance(case, dict) and case["status"] == "open"
    case_id = str(case["id"])
    ok_cli_as(db, "nurse-a", "controlled", "investigation-start", case_id)
    ok_cli_as(db, "nurse-a", "controlled", "investigation-note", case_id, "--note", "recount done")
    # The investigator cannot resolve their own case.
    assert (
        run_cli_as(
            db,
            "nurse-a",
            "controlled",
            "investigation-resolve",
            case_id,
            "--resolution",
            "found it",
        )
        == 1
    )
    resolved = ok_json_as(
        db,
        "mgr",
        capsys,
        "controlled",
        "investigation-resolve",
        case_id,
        "--resolution",
        "waste entry located",
    )
    assert isinstance(resolved, dict) and resolved["status"] == "resolved"
    shown = ok_json_as(db, "mgr", capsys, "controlled", "investigation-show", case_id)
    assert isinstance(shown, dict) and len(shown["notes"]) == 3
    listing = ok_json_as(
        db, "mgr", capsys, "controlled", "investigation-list", "--status", "resolved"
    )
    assert isinstance(listing, list) and len(listing) == 1
    signoff = ok_json_as(
        db,
        "mgr",
        capsys,
        "controlled",
        "signoff",
        "--sku",
        "KET",
        "--counted-quantity",
        "9",
        "--counted-by",
        "nurse-a",
        "--unit-price",
        "12.50",
        "--period-start",
        DAY,
        "--period-end",
        DAY,
    )
    assert isinstance(signoff, dict)
    assert signoff["variance_units"] == -1 and signoff["variance_cents"] == -1250
    assert signoff["investigation_id"] is not None
    signoffs = ok_json_as(db, "mgr", capsys, "controlled", "signoffs", "--sku", "KET")
    assert isinstance(signoffs, list) and len(signoffs) == 1
    # Closed period: a further controlled movement refuses, exit 1.
    assert (
        run_cli_as(
            db,
            "nurse-a",
            "medicine",
            "receive",
            "--sku",
            "KET",
            "--lot",
            "L2",
            "--expires-on",
            "2099-01-01",
            "--quantity",
            "1",
            "--witness",
            "nurse-b",
        )
        == 1
    )


def test_strict_mode_manager_only_signoff_resolve_export(
    db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ok_cli_as(db, "root", "actor", "add", "--name", "root", "--role", "admin")
    ok_cli_as(db, "root", "actor", "add", "--name", "mgr", "--role", "manager")
    ok_cli_as(db, "root", "actor", "add", "--name", "nurse-a", "--role", "nurse")
    ok_cli_as(db, "root", "settings", "strict-actor", "--on")
    case = ok_json_as(
        db,
        "nurse-a",
        capsys,
        "controlled",
        "investigation-open",
        "--sku",
        "KET",
        "--variance-units",
        "-1",
        "--note",
        "short",
    )
    assert isinstance(case, dict)
    ok_cli_as(db, "nurse-a", "controlled", "investigation-start", str(case["id"]))
    assert (
        run_cli_as(
            db,
            "nurse-a",
            "controlled",
            "investigation-resolve",
            str(case["id"]),
            "--resolution",
            "done",
        )
        == 1
    )
    ok_cli_as(
        db, "mgr", "controlled", "investigation-resolve", str(case["id"]), "--resolution", "done"
    )
    assert (
        run_cli_as(
            db,
            "nurse-a",
            "controlled",
            "signoff",
            "--sku",
            "KET",
            "--counted-quantity",
            "10",
            "--counted-by",
            "mgr",
            "--unit-price",
            "1.00",
            "--period-start",
            DAY,
            "--period-end",
            DAY,
        )
        == 1
    )
    assert (
        run_cli_as(
            db,
            "nurse-a",
            "controlled",
            "export",
            "--from",
            DAY,
            "--to",
            DAY,
            "--format",
            "json",
            "--out",
            str(tmp_path / "r.json"),
        )
        == 1
    )
    ok_cli_as(
        db,
        "mgr",
        "controlled",
        "export",
        "--from",
        DAY,
        "--to",
        DAY,
        "--format",
        "json",
        "--out",
        str(tmp_path / "r.json"),
    )
    # Reads stay open to any registered actor.
    ok_cli_as(db, "nurse-a", "controlled", "register", "--from", DAY, "--to", DAY)
