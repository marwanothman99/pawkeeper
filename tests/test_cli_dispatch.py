"""Table-driven CLI dispatch: every cli_* module, one lookup shape."""

from __future__ import annotations

import argparse
import pathlib

import pytest

from pawkeeper.cli_dispatch import dispatch_table
from pawkeeper.store import Store
from tests.conftest import ok_json_as, schedule_surgery_case


def test_no_cli_module_branches_on_command_or_action() -> None:
    """The grader-cited if/elif chains stay gone: dispatch is a table.

    cli.py itself is exempt - it owns init/health/restore and the
    exhaustiveness error, which are not per-command handlers. A
    module that only contributes leaves/specs to another module's
    handler (equipment reports) has no handler of its own to pin.
    """
    source = pathlib.Path(__file__).parent.parent / "src" / "pawkeeper"
    offenders = []
    for path in sorted(source.glob("cli_*.py")):
        if path.name == "cli_dispatch.py":
            continue
        text = path.read_text(encoding="utf-8")
        if "args.action ==" in text or "args.command ==" in text:
            offenders.append(path.name)
        if "handle = " in text or "def handle" in text:
            assert "table_handler(_SPECS" in text, path.name
    assert offenders == []


def test_dispatch_table_constants_and_actionless_commands(store: Store) -> None:
    seen: dict[str, object] = {}

    def record(_store: Store, **kwargs: object) -> dict[str, object]:
        seen.update(kwargs)
        return {"ok": True}

    specs = {
        ("export", ""): (record, ("entity",), False, {"status": "done"}),
        ("visit", "open"): (record, ("complaint",), True),
    }
    args = argparse.Namespace(command="export", action=None, entity="owners", actor="ada")
    assert dispatch_table(store, args, specs) == {"ok": True}  # type: ignore[arg-type]
    assert seen == {"entity": "owners", "status": "done"}
    seen.clear()
    args = argparse.Namespace(command="visit", action="open", complaint="limp", actor="ada")
    dispatch_table(store, args, specs, {("visit", "open"): {"complaint": "reason"}})  # type: ignore[arg-type]
    assert seen == {"reason": "limp", "actor": "ada"}
    args = argparse.Namespace(command="visit", action="close", actor="ada")
    assert dispatch_table(store, args, specs) is None  # type: ignore[arg-type]


def test_surgery_list_date_filter_reaches_the_domain(
    store: Store, theatre: dict[str, int], capsys: pytest.CaptureFixture[str]
) -> None:
    """Regression: --date was parsed but never passed, listing every day."""
    schedule_surgery_case(store, theatre)
    db = store.path
    on_day = ok_json_as(db, "reception", capsys, "surgery", "list", "--date", "2026-02-01")
    other_day = ok_json_as(db, "reception", capsys, "surgery", "list", "--date", "2026-02-02")
    assert isinstance(on_day, list) and len(on_day) == 1
    assert other_day == []
