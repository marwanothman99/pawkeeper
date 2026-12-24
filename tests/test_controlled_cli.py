"""Controlled audit CLI: text, JSON, exit codes and strict-mode roles."""

from __future__ import annotations

import json
import shlex
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from pawkeeper.cli import main as cli_main
from tests.conftest import ok_cli_as as ok
from tests.conftest import ok_json_as as ok_json
from tests.conftest import run_cli_as as cli

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="shlex.split corrupts Windows paths"
)

DAY = datetime.now(timezone.utc).date().isoformat()
PERIOD = f"--from {DAY} --to {DAY}"


def run(db: Path, actor: str, argv: str) -> int:
    return cli(db, actor, *shlex.split(argv))


def run_ok(db: Path, actor: str, argv: str) -> None:
    ok(db, actor, *shlex.split(argv))


def run_json(
    db: Path, actor: str, capsys: pytest.CaptureFixture[str], argv: str
) -> tuple[int, object]:
    capsys.readouterr()
    code = cli_main(["--db", str(db), "--actor", actor, "--json", *shlex.split(argv)])
    return code, json.loads(capsys.readouterr().out)


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    path = tmp_path / "pawkeeper.db"
    run_ok(path, "mgr", "init")
    run_ok(path, "mgr", "medicine add --sku KET --name Ketamine --unit vials --controlled")
    run_ok(
        path,
        "nurse-a",
        "medicine receive --sku KET --lot L1"
        " --expires-on 2099-01-01 --quantity 10 --witness nurse-b",
    )
    return path


def test_register_waste_activity_text_and_json(
    db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_ok(
        db,
        "nurse-a",
        "medicine adjust --sku KET --lot L1 --delta -2"
        " --kind waste --reason 'broken vial' --witness nurse-b",
    )
    code, payload = run_json(db, "mgr", capsys, f"controlled register {PERIOD}")
    assert code == 0 and isinstance(payload, dict)
    assert payload["proofs"][0]["closing_units"] == 8 and payload["failed"] == 0
    capsys.readouterr()
    assert run(db, "mgr", f"controlled waste {PERIOD}") == 0
    assert "units_wasted=2" in capsys.readouterr().out
    for verb in ("activity", "witness-audit"):
        code, payload = run_json(db, "mgr", capsys, f"controlled {verb} {PERIOD}")
        assert code == 0 and isinstance(payload, dict) and payload["failed"] == 0
    # Unusable input is exit 2; an unknown medicine is a negative answer.
    assert run(db, "mgr", f"controlled register --from not-a-date --to {DAY}") == 2
    assert run(db, "mgr", f"controlled register {PERIOD} --sku NOPE") == 1


def test_findings_exit_one_and_verify_tamper(
    db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "register.json"
    result = ok_json(
        db, "mgr", capsys, *shlex.split(f"controlled export {PERIOD} --format json --out {out}")
    )
    assert isinstance(result, dict) and result["entries"] == 1
    code, payload = run_json(db, "mgr", capsys, f"controlled verify --in {out} --format json")
    assert code == 0 and isinstance(payload, dict) and payload["valid"] is True
    payload = json.loads(out.read_text(encoding="utf-8"))
    payload["entries"][0]["quantity_delta"] = 9
    out.write_text(json.dumps(payload), encoding="utf-8")
    capsys.readouterr()
    assert run(db, "mgr", f"controlled verify --in {out} --format json") == 1
    assert "valid=False" in capsys.readouterr().out
    missing = tmp_path / "missing.json"
    assert run(db, "mgr", f"controlled verify --in {missing} --format json") == 2


def test_investigation_and_signoff_flow_with_guard(
    db: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    case = ok_json(
        db,
        "nurse-a",
        capsys,
        *shlex.split(
            "controlled investigation-open --sku KET --variance-units -1"
            " --note 'one vial short at handover'"
        ),
    )
    assert isinstance(case, dict) and case["status"] == "open"
    case_id = case["id"]
    run_ok(db, "nurse-a", f"controlled investigation-start {case_id}")
    run_ok(db, "nurse-a", f"controlled investigation-note {case_id} --note 'recount done'")
    # The investigator cannot resolve their own case.
    assert (
        run(db, "nurse-a", f"controlled investigation-resolve {case_id} --resolution 'found it'")
        == 1
    )
    resolved = ok_json(
        db,
        "mgr",
        capsys,
        *shlex.split(
            f"controlled investigation-resolve {case_id} --resolution 'waste entry located'"
        ),
    )
    assert isinstance(resolved, dict) and resolved["status"] == "resolved"
    shown = ok_json(db, "mgr", capsys, "controlled", "investigation-show", str(case_id))
    assert isinstance(shown, dict) and len(shown["notes"]) == 3
    listing = ok_json(
        db, "mgr", capsys, *shlex.split("controlled investigation-list --status resolved")
    )
    assert isinstance(listing, list) and len(listing) == 1
    signoff = ok_json(
        db,
        "mgr",
        capsys,
        *shlex.split(
            "controlled signoff --sku KET --counted-quantity 9 --counted-by nurse-a"
            f" --unit-price 12.50 --period-start {DAY} --period-end {DAY}"
        ),
    )
    assert isinstance(signoff, dict)
    assert signoff["variance_units"] == -1 and signoff["variance_cents"] == -1250
    assert signoff["investigation_id"] is not None
    signoffs = ok_json(db, "mgr", capsys, "controlled", "signoffs", "--sku", "KET")
    assert isinstance(signoffs, list) and len(signoffs) == 1
    # Closed period: a further controlled movement refuses, exit 1.
    assert (
        run(
            db,
            "nurse-a",
            "medicine receive --sku KET --lot L2"
            " --expires-on 2099-01-01 --quantity 1 --witness nurse-b",
        )
        == 1
    )


def test_strict_mode_manager_only_signoff_resolve_export(
    db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, role in (("root", "admin"), ("mgr", "manager"), ("nurse-a", "nurse")):
        run_ok(db, "root", f"actor add --name {name} --role {role}")
    run_ok(db, "root", "settings strict-actor --on")
    case = ok_json(
        db,
        "nurse-a",
        capsys,
        *shlex.split("controlled investigation-open --sku KET --variance-units -1 --note short"),
    )
    assert isinstance(case, dict)
    run_ok(db, "nurse-a", f"controlled investigation-start {case['id']}")
    assert (
        run(db, "nurse-a", f"controlled investigation-resolve {case['id']} --resolution done") == 1
    )
    run_ok(db, "mgr", f"controlled investigation-resolve {case['id']} --resolution done")
    assert (
        run(
            db,
            "nurse-a",
            "controlled signoff --sku KET --counted-quantity 10"
            f" --counted-by mgr --unit-price 1.00 --period-start {DAY} --period-end {DAY}",
        )
        == 1
    )
    out = tmp_path / "r.json"
    assert run(db, "nurse-a", f"controlled export {PERIOD} --format json --out {out}") == 1
    run_ok(db, "mgr", f"controlled export {PERIOD} --format json --out {out}")
    # Reads stay open to any registered actor.
    run_ok(db, "nurse-a", f"controlled register {PERIOD}")
