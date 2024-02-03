"""Hash-chained controlled-register export and offline verification.

Each exported entry carries a SHA-256 ``chain_hash`` over the previous
hash and the entry's canonical JSON, so editing, deleting or
reordering any entry breaks every later link. Verification recomputes
the chain from the file alone and names the first break. The chain
proves the export was not altered after writing; it cannot prove the
database itself was honest when exported (see SECURITY.md).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from pathlib import Path
from typing import Any

from vetora.common import now_iso
from vetora.controlled_audit import AuditPeriod, register_extract
from vetora.errors import ValidationError
from vetora.store import Store
from vetora.transfer import write_private
from vetora.validation import require_choice

CHAIN_FIELDS = (
    "movement_id",
    "branch_code",
    "sku",
    "lot",
    "kind",
    "quantity_delta",
    "balance_after",
    "reason",
    "actor",
    "witness",
    "animal_id",
    "visit_id",
    "surgery_case_id",
    "created_at",
)
_GENESIS = "0" * 64


def _chain_hash(previous: str, entry: dict[str, Any]) -> str:
    canonical = json.dumps(
        {field: entry.get(field) for field in CHAIN_FIELDS}, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(f"{previous}\n{canonical}".encode()).hexdigest()


def _chained(entries: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str]:
    previous = _GENESIS
    chained = []
    for entry in entries:
        previous = _chain_hash(previous, entry)
        chained.append({**{f: entry.get(f) for f in CHAIN_FIELDS}, "chain_hash": previous})
    return chained, previous


def export_register(
    store: Store, period: AuditPeriod, *, export_format: str, out_path: str
) -> dict[str, Any]:
    """Write the register extract with a SHA-256 chain over its entries.

    Each entry's ``chain_hash`` covers the previous hash and the
    entry's canonical JSON, so editing, deleting or reordering any
    exported entry breaks every later link; ``verify_register_export``
    recomputes the chain offline and names the first break. The chain
    proves the export was not altered after writing - it cannot prove
    the database itself was honest when exported (see SECURITY.md).
    """
    require_choice(export_format, ("csv", "json"), field="format", include_value=False)
    extract = register_extract(store, period)
    chained, head = _chained(extract["entries"])
    if export_format == "json":
        payload = {
            "format": "vetora-controlled-register",
            "exported_at": now_iso(),
            "from_date": period.from_date,
            "to_date": period.to_date,
            "branch": period.branch,
            "sku": period.sku,
            "entries": chained,
            "head_hash": head,
        }
        text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    else:
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=[*CHAIN_FIELDS, "chain_hash"])
        writer.writeheader()
        for entry in chained:
            writer.writerow({key: _csv_cell(value) for key, value in entry.items()})
        text = buffer.getvalue()
    write_private(Path(out_path), text)
    return {
        "path": out_path,
        "format": export_format,
        "entries": len(chained),
        "head_hash": head,
        "findings": extract["findings"],
        "failed": extract["failed"],
    }


def _csv_cell(value: Any) -> Any:
    if value is None:
        return ""
    # Neutralise spreadsheet formula injection in free-text cells;
    # verify strips the apostrophe back off before hashing.
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


def verify_register_export(*, in_path: str, export_format: str) -> dict[str, Any]:
    """Recompute an exported register's hash chain and report the first break."""
    require_choice(export_format, ("csv", "json"), field="format", include_value=False)
    try:
        text = Path(in_path).read_text(encoding="utf-8")
    except OSError as exc:
        raise ValidationError(f"cannot read {in_path}: {exc}") from exc
    entries, head = (
        _read_json_export(text, in_path)
        if export_format == "json"
        else (_read_csv_export(text, in_path), None)
    )
    previous = _GENESIS
    first_break: int | None = None
    for entry in entries:
        previous = _chain_hash(previous, entry)
        if entry.get("chain_hash") != previous:
            first_break = int(entry["movement_id"])
            break
    if first_break is None and head is not None and head != previous:
        first_break = int(entries[-1]["movement_id"]) if entries else 0
    return {
        "path": in_path,
        "format": export_format,
        "entries": len(entries),
        "valid": first_break is None,
        "first_break_movement_id": first_break,
        "head_hash": previous,
        "failed": 0 if first_break is None else 1,
    }


def _read_json_export(text: str, in_path: str) -> tuple[list[dict[str, Any]], str | None]:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"{in_path} is not valid JSON: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("entries"), list):
        raise ValidationError(f"{in_path} is not a controlled-register export")
    entries = []
    for raw in payload["entries"]:
        if not isinstance(raw, dict) or not isinstance(raw.get("movement_id"), int):
            raise ValidationError(f"{in_path} has a malformed register entry")
        entries.append(raw)
    head = payload.get("head_hash")
    return entries, head if isinstance(head, str) else None


def _read_csv_export(text: str, in_path: str) -> list[dict[str, Any]]:
    reader = csv.DictReader(io.StringIO(text))
    missing = [f for f in (*CHAIN_FIELDS, "chain_hash") if f not in (reader.fieldnames or [])]
    if missing:
        raise ValidationError(f"{in_path} is missing the {missing[0]} column")
    rows = list(reader)
    entries = []
    for row in rows:
        entry: dict[str, Any] = {}
        for field in (*CHAIN_FIELDS, "chain_hash"):
            value = row.get(field)
            if value is None:
                raise ValidationError(f"{in_path} is missing the {field} column")
            if field in ("movement_id", "quantity_delta", "balance_after"):
                try:
                    entry[field] = int(value)
                except ValueError as exc:
                    raise ValidationError(
                        f"{in_path} has a non-integer {field}: {value!r}"
                    ) from exc
            elif field in ("animal_id", "visit_id", "surgery_case_id"):
                entry[field] = int(value) if value else None
            elif value == "" and field == "witness":
                entry[field] = None
            elif value[:2] in ("'=", "'+", "'-", "'@"):
                entry[field] = value[1:]
            else:
                entry[field] = value
        entries.append(entry)
    return entries
