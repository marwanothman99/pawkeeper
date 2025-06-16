#!/usr/bin/env python3
"""Measure code duplication so it can be gated in CI.

Reports non-blank non-comment lines, exact duplicate-line share (raw
and filtered to lines that carry meaning), repeated 6-line blocks and
near-duplicate function pairs. Exits 1 when a ceiling is exceeded.
Ceilings are ratcheted to the measured level; lower them as
duplication falls, never raise them to make a change pass.
"""

from __future__ import annotations

import ast
import collections
import difflib
import pathlib
import sys

# Ratcheted ceilings, measured 2026-12-22. Lower only.
MAX_FILTERED_DUPLICATE_PCT = 23.51
MAX_REPEATED_BLOCKS = 29
MAX_NEAR_DUPLICATE_PAIRS = 0

TRIVIAL = {")", "]", "}", "return None", "else:", "try:", "pass"}


def meaningful(line: str) -> bool:
    return len(line) >= 12 and line not in TRIVIAL and not line.startswith(("import ", "from "))


def measure(root: pathlib.Path) -> dict[str, float]:
    files = sorted([*(root / "src").rglob("*.py"), *(root / "tests").rglob("*.py")])
    lines: list[str] = []
    blocks: collections.Counter[tuple[str, ...]] = collections.Counter()
    functions: list[tuple[str, list[str]]] = []
    for path in files:
        raw = path.read_text(encoding="utf-8").splitlines()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        # Import statements are declarations, not duplicated logic.
        import_lines = {
            number
            for node in ast.walk(tree)
            if isinstance(node, ast.Import | ast.ImportFrom)
            for number in range(node.lineno, (node.end_lineno or node.lineno) + 1)
        }
        normalised = [
            stripped
            for number, line in enumerate(raw, start=1)
            if number not in import_lines
            and (stripped := line.strip())
            and not stripped.startswith("#")
        ]
        lines.extend(normalised)
        for index in range(len(normalised) - 5):
            blocks[tuple(normalised[index : index + 6])] += 1
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.end_lineno - node.lineno >= 8:
                body = [
                    stripped
                    for line in raw[node.lineno : node.end_lineno]
                    if (stripped := line.strip()) and not stripped.startswith("#")
                ]
                functions.append((f"{path.relative_to(root)}:{node.name}", body))
    filtered = [line for line in lines if meaningful(line)]
    duplicate = sum(count - 1 for count in collections.Counter(filtered).values() if count > 1)
    repeated = sum(count - 1 for count in blocks.values() if count > 1)
    pairs = 0
    for index, (_, body_a) in enumerate(functions):
        for _, body_b in functions[index + 1 :]:
            if difflib.SequenceMatcher(None, body_a, body_b).ratio() >= 0.80:
                pairs += 1
    return {
        "files": float(len(files)),
        "lines": float(len(lines)),
        "filtered_duplicate_pct": duplicate / max(len(filtered), 1) * 100,
        "repeated_6line_blocks": float(repeated),
        "near_duplicate_pairs": float(pairs),
    }


def main() -> int:
    root = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path(".")
    stats = measure(root)
    print(
        f"files={stats['files']:.0f} nonblank_noncomment={stats['lines']:.0f} "
        f"filtered_duplicate={stats['filtered_duplicate_pct']:.2f}% "
        f"repeated_6line_blocks={stats['repeated_6line_blocks']:.0f} "
        f"near_duplicate_pairs={stats['near_duplicate_pairs']:.0f}"
    )
    failures = []
    if stats["filtered_duplicate_pct"] > MAX_FILTERED_DUPLICATE_PCT:
        failures.append("filtered duplicate share above ceiling")
    if stats["repeated_6line_blocks"] > MAX_REPEATED_BLOCKS:
        failures.append("repeated 6-line blocks above ceiling")
    if stats["near_duplicate_pairs"] > MAX_NEAR_DUPLICATE_PAIRS:
        failures.append("near-duplicate function pairs above ceiling")
    for failure in failures:
        print(f"duplication gate: {failure}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
