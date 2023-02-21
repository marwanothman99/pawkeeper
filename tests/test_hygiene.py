"""The tracked tree must never contain internal notes or private material."""

import subprocess
from pathlib import Path

FORBIDDEN_NAMES = {
    "STATE.md",
    "TODO.md",
    "PLAN.md",
    "NOTES.md",
    "SCRATCH.md",
    ".env",
}
FORBIDDEN_SUFFIXES = (".log", ".db", ".bak", ".swp", ".swo")


def test_tracked_tree_has_no_internal_files() -> None:
    root = Path(__file__).resolve().parents[1]
    if not (root / ".git").exists():
        return  # installed sdist: no tracked tree to inspect
    result = subprocess.run(
        ["git", "ls-files"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    tracked = [line for line in result.stdout.splitlines() if line]
    offenders = [
        path
        for path in tracked
        if Path(path).name in FORBIDDEN_NAMES or path.endswith(FORBIDDEN_SUFFIXES)
    ]
    assert offenders == []
