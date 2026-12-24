import json
import logging
from pathlib import Path

import pytest

from pawkeeper.cli import main
from pawkeeper.errors import ValidationError
from pawkeeper.health import health_report
from pawkeeper.observability import configure_logging
from pawkeeper.store import Store


def test_health_report_ok_with_counts(store: Store, clinic: dict[str, int]) -> None:
    report = health_report(store)
    assert report["status"] == "ok"
    assert report["checks"] == {
        "integrity": True,
        "foreign_keys": True,
        "schema_current": True,
    }
    assert report["counts"]["owners"] == 1
    assert report["counts"]["animals"] == 1
    assert report["foreign_key_violations"] == 0


def test_health_command_json_and_exit_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "clinic.db"
    assert main(["--db", str(db), "--json", "health"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"
    assert payload["schema_version"] == payload["expected_schema_version"]


def test_structured_json_logging_to_file(tmp_path: Path) -> None:
    log_file = tmp_path / "pawkeeper.log"
    db = tmp_path / "clinic.db"
    code = main(
        [
            "--db",
            str(db),
            "--log-level",
            "INFO",
            "--log-format",
            "json",
            "--log-file",
            str(log_file),
            "health",
        ]
    )
    assert code == 0
    record = json.loads(log_file.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert record["message"] == "command completed"
    assert record["command"] == "health"
    assert record["exit_status"] == 0
    assert record["level"] == "INFO"


def test_invalid_log_options_fail_loudly(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="log level"):
        configure_logging(level="chatty")
    with pytest.raises(ValidationError, match="log format"):
        configure_logging(log_format="xml")
    with pytest.raises(ValidationError, match="cannot open log file"):
        configure_logging(log_file=str(tmp_path / "missing" / "x.log"))


def test_text_logging_configures_handler() -> None:
    logger = configure_logging(level="debug", log_format="text")
    assert logger.level == logging.DEBUG
    assert len(logger.handlers) == 1


def test_health_report_degraded_on_foreign_key_violation(store: Store) -> None:
    store.connection.execute("PRAGMA foreign_keys = OFF")
    store.connection.execute(
        "INSERT INTO animals (owner_id, name, species, sex, created_at)"
        " VALUES (999, 'Ghost', 'cat', 'unknown', '2026-01-01T00:00:00Z')"
    )
    report = health_report(store)
    assert report["status"] == "degraded"
    assert report["checks"]["foreign_keys"] is False
    assert report["foreign_key_violations"] == 1
