"""File helpers shared by every exporter and importer.

Split from ``pawkeeper.transfer``: formula-neutralised CSV cells,
private (0600) file writes and bounded text reads, so bundle, HL7,
controlled-register and payroll exports share exactly one
implementation of each safety rule.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from pawkeeper.errors import ValidationError


def csv_cell(value: Any) -> Any:
    """One CSV cell, neutralised against spreadsheet formula injection.

    A free-text value a spreadsheet would evaluate (leading ``= + - @``,
    optionally after spaces/tabs it trims) is prefixed with an apostrophe.
    CSV import strips that apostrophe back off, so exports round-trip.
    Shared by every CSV exporter; JSON needs no neutralisation.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        stripped = value.lstrip(" \t")
        if stripped[:1] in ("=", "+", "-", "@") or value[:1] in ("\t", "\r"):
            return "'" + value
    return value


def write_private(path: Path, text: str) -> None:
    """Write a private (0600) export file; shared by every exporter."""
    try:
        if path.parent != Path(""):
            path.parent.mkdir(parents=True, exist_ok=True)
        # Create with 0600 from the first byte; chmod-after-write would
        # leave a window at the umask default for client data.
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                descriptor = -1
                handle.write(text)
        finally:
            if descriptor >= 0:
                os.close(descriptor)
    except OSError as exc:
        raise ValidationError(f"cannot write {path}: {exc}") from exc


def read_bounded_text(path: Path, *, limit: int) -> str:
    """Read an import/validate file, refusing oversize or non-UTF-8 input.

    The size check runs before the read so a hostile or accidental huge
    file is refused from its metadata, not loaded into memory first.
    """
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ValidationError(f"cannot read {path}: {exc}") from exc
    if size > limit:
        raise ValidationError(f"{path} is {size} bytes; the limit is {limit}")
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValidationError(f"cannot read {path}: {exc}") from exc
