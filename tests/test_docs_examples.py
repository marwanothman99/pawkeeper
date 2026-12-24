"""Every pawkeeper command documented in the README must actually work.

The bash blocks are executed in order against a fresh directory, the
way a new user would copy-paste them. A documented example that fails
is a documentation bug this test exists to catch.
"""

from __future__ import annotations

import re
import shlex
import sys
from pathlib import Path

import pytest

from pawkeeper.cli import main

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="shlex.split corrupts Windows paths"
)

ROOT = Path(__file__).resolve().parent.parent


def documented_commands() -> list[list[str]]:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    commands: list[list[str]] = []
    for block in re.findall(r"```bash\n(.*?)```", text, flags=re.S):
        joined = block.replace("\\\n", " ")
        for line in joined.splitlines():
            line = line.strip()
            if line.startswith("pawkeeper "):
                commands.append(shlex.split(line)[1:])
    return commands


def test_readme_examples_run_in_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    commands = documented_commands()
    assert len(commands) >= 25, "README examples disappeared; update this test"
    for argv in commands:
        code = main(argv)
        output = capsys.readouterr()
        assert (
            code == 0
        ), f"documented command failed ({code}): pawkeeper {' '.join(argv)}\n{output.err}"


def test_command_reference_covers_every_command() -> None:
    """Each top-level command in the parser is documented by name."""
    from pawkeeper.cli import build_parser

    parser = build_parser()
    subparsers = [
        action for action in parser._actions if action.dest == "command" and action.choices
    ]
    commands = set(subparsers[0].choices)
    reference = (ROOT / "docs" / "command-reference.md").read_text(encoding="utf-8")
    missing = {name for name in commands if f"pawkeeper {name}" not in reference}
    assert missing == set(), f"undocumented commands: {sorted(missing)}"
