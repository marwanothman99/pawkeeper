"""Import and export: CSV/JSON per entity, plus a full JSON snapshot.

Exports read through a closed allowlist of entity queries - identifiers
never come from user input. Imports apply row by row inside one
transaction with a savepoint per row: a bad row is reported with its
typed error and skipped, good rows commit, and the result is reported
as partial (exit 1) rather than dressed as success. Unknown fields in
an import row refuse that row; nothing is silently ignored.
"""

from __future__ import annotations

import csv
import io
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from vetora.boarding import create_kennel
from vetora.common import now_iso, row_dict
from vetora.errors import ValidationError, VetoraError
from vetora.inventory import create_medicine
from vetora.prices import create_price_item
from vetora.registry import create_animal, create_owner, create_room, create_staff
from vetora.store import Store
from vetora.validation import require_actor

ENTITY_QUERIES: dict[str, str] = {
    "owners": "SELECT id, full_name, email, phone, address, created_at FROM owners ORDER BY id",
    "animals": "SELECT id, owner_id, name, species, breed, sex, neutered, birth_date,"
    " microchip, weight_grams, created_at FROM animals ORDER BY id",
    "staff": "SELECT id, full_name, role, email, active, created_at FROM staff ORDER BY id",
    "rooms": "SELECT id, name, kind, created_at FROM rooms ORDER BY id",
    "appointments": "SELECT id, animal_id, veterinarian_id, room_id, starts_at, ends_at,"
    " reason, status, created_at FROM appointments ORDER BY id",
    "visits": "SELECT id, animal_id, veterinarian_id, appointment_id, started_at, ended_at,"
    " status, presenting_complaint, notes, weight_grams, created_at FROM visits ORDER BY id",
    "vaccinations": "SELECT id, animal_id, visit_id, vaccine, batch, administered_on,"
    " due_on, administered_by, created_at FROM vaccinations ORDER BY id",
    "price_items": "SELECT id, code, name, unit_cents, active, created_at"
    " FROM price_items ORDER BY id",
    "invoices": "SELECT id, owner_id, visit_id, appointment_id, status, discount_cents,"
    " tax_rate_bps, created_by, issued_by, issued_at, created_at FROM invoices ORDER BY id",
    "kennels": "SELECT id, name, capacity, max_weight_grams, isolation, created_at"
    " FROM kennels ORDER BY id",
    "boarding_stays": "SELECT id, animal_id, kennel_id, starts_at, ends_at, status,"
    " feeding_notes, medication_notes, created_at FROM boarding_stays ORDER BY id",
    "medicines": "SELECT id, sku, name, unit, controlled, reorder_level, created_at"
    " FROM medicines ORDER BY id",
    "medicine_batches": "SELECT id, medicine_id, lot, expires_on, quantity_on_hand,"
    " created_at FROM medicine_batches ORDER BY id",
    "audit_log": "SELECT id, actor, action, entity, entity_id, detail, created_at"
    " FROM audit_log ORDER BY id",
}

EXPORT_FORMATS = ("csv", "json")


def _entity_rows(store: Store, entity: str) -> list[dict[str, Any]]:
    query = ENTITY_QUERIES.get(entity)
    if query is None:
        raise ValidationError(
            f"unknown entity {entity!r}; expected one of {', '.join(sorted(ENTITY_QUERIES))}"
        )
    return [row_dict(row) for row in store.connection.execute(query).fetchall()]


def export_entity(
    store: Store, *, entity: str, export_format: str, out_path: str
) -> dict[str, Any]:
    if export_format not in EXPORT_FORMATS:
        raise ValidationError(f"format must be one of {', '.join(EXPORT_FORMATS)}")
    rows = _entity_rows(store, entity)
    if export_format == "json":
        text = json.dumps(rows, indent=2, sort_keys=True) + "\n"
    else:
        buffer = io.StringIO()
        fieldnames = list(rows[0].keys()) if rows else _columns(store, entity)
        writer = csv.DictWriter(buffer, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: "" if value is None else value for key, value in row.items()})
        text = buffer.getvalue()
    _write_private(Path(out_path), text)
    return {"entity": entity, "format": export_format, "rows": len(rows), "path": out_path}


def _columns(store: Store, entity: str) -> list[str]:
    cursor = store.connection.execute(ENTITY_QUERIES[entity] + " LIMIT 0")
    return [str(column[0]) for column in cursor.description]


def export_snapshot(store: Store, *, out_path: str) -> dict[str, Any]:
    """Every table as one JSON document, for archival or migration."""
    tables = {entity: _entity_rows(store, entity) for entity in ENTITY_QUERIES}
    payload = {
        "schema_version": store.schema_version,
        "exported_at": now_iso(),
        "tables": tables,
    }
    _write_private(Path(out_path), json.dumps(payload, indent=2, sort_keys=True) + "\n")
    return {
        "path": out_path,
        "schema_version": store.schema_version,
        "rows": {entity: len(rows) for entity, rows in tables.items()},
    }


def _write_private(path: Path, text: str) -> None:
    try:
        if path.parent != Path(""):
            path.parent.mkdir(parents=True, exist_ok=True)
        # Create with 0600 from the first byte; chmod-after-write would
        # leave a window at the umask default for client data.
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                descriptor = -1
                handle.write(text)
        finally:
            if descriptor >= 0:
                os.close(descriptor)
    except OSError as exc:
        raise ValidationError(f"cannot write {path}: {exc}") from exc


# Import specifications: field -> converter kind. Anything not listed
# (besides an exported ``id``/``created_at``, which are ignored on the
# way back in) refuses the row.
_IMPORT_SPECS: dict[str, dict[str, str]] = {
    "owners": {"full_name": "text", "email": "text", "phone": "text?", "address": "text?"},
    "animals": {
        "owner_id": "int",
        "name": "text",
        "species": "text",
        "breed": "text?",
        "sex": "text",
        "neutered": "bool",
        "birth_date": "text?",
        "microchip": "text?",
        "weight_grams": "int?",
    },
    "staff": {"full_name": "text", "role": "text", "email": "text", "active": "bool?"},
    "rooms": {"name": "text", "kind": "text"},
    "price_items": {
        "code": "text",
        "name": "text",
        "unit_price": "text",
        "active": "bool?",
    },
    "medicines": {
        "sku": "text",
        "name": "text",
        "unit": "text",
        "controlled": "bool",
        "reorder_level": "int",
    },
    "kennels": {
        "name": "text",
        "capacity": "int",
        "max_weight_grams": "int?",
        "isolation": "bool",
    },
}
# Export-only fields: row ids and creation stamps are regenerated on
# import, and unit_cents is converted to unit_price above. Everything
# else an export carries (including active) round-trips.
_IGNORED_FIELDS = {"id", "created_at", "unit_cents"}


def _convert(value: Any, kind: str, field: str) -> Any:
    if value is None or (isinstance(value, str) and value.strip() == ""):
        if kind.endswith("?"):
            return None
        raise ValidationError(f"{field} is required")
    base = kind.rstrip("?")
    if base == "text":
        if not isinstance(value, str):
            raise ValidationError(f"{field} must be text")
        return value
    if base == "int":
        if isinstance(value, bool):
            raise ValidationError(f"{field} must be an integer")
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise ValidationError(f"{field} must be an integer, got {value!r}") from exc
    if base == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, int) and value in (0, 1):
            return bool(value)
        if isinstance(value, str) and value.strip().lower() in ("true", "false", "1", "0"):
            return value.strip().lower() in ("true", "1")
        raise ValidationError(f"{field} must be a boolean, got {value!r}")
    raise AssertionError(kind)  # pragma: no cover


def _creators(store: Store, actor: str) -> dict[str, Callable[[dict[str, Any]], Any]]:
    return {
        "owners": lambda row: create_owner(store, actor=actor, **row),
        "animals": lambda row: create_animal(store, actor=actor, **row),
        "staff": lambda row: create_staff(store, actor=actor, **row),
        "rooms": lambda row: create_room(store, actor=actor, **row),
        "price_items": lambda row: create_price_item(store, actor=actor, **row),
        "medicines": lambda row: create_medicine(store, actor=actor, **row),
        "kennels": lambda row: create_kennel(store, actor=actor, **row),
    }


def _read_rows(path: Path, import_format: str) -> list[dict[str, Any]]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValidationError(f"cannot read {path}: {exc}") from exc
    if import_format == "json":
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValidationError(f"{path} is not valid JSON: {exc}") from exc
        if not isinstance(parsed, list) or not all(isinstance(row, dict) for row in parsed):
            raise ValidationError("JSON import must be a list of objects")
        return parsed
    if import_format == "csv":
        reader = csv.DictReader(io.StringIO(text))
        if reader.fieldnames is None:
            raise ValidationError(f"{path} has no CSV header row")
        rows = []
        for row in reader:
            if None in row:
                raise ValidationError("a CSV row has more fields than the header")
            rows.append(dict(row))
        return rows
    raise ValidationError(f"format must be one of {', '.join(EXPORT_FORMATS)}")


def import_entity(
    store: Store, *, actor: str, entity: str, import_format: str, in_path: str
) -> dict[str, Any]:
    actor = require_actor(actor)
    spec = _IMPORT_SPECS.get(entity)
    if spec is None:
        raise ValidationError(
            f"entity {entity!r} is not importable; expected one of"
            f" {', '.join(sorted(_IMPORT_SPECS))}"
        )
    rows = _read_rows(Path(in_path), import_format)
    creator = _creators(store, actor)[entity]
    imported = 0
    errors: list[dict[str, Any]] = []
    with store.transaction():
        for index, raw in enumerate(rows, start=1):
            store.connection.execute("SAVEPOINT import_row")
            try:
                unknown = set(raw) - set(spec) - _IGNORED_FIELDS
                if unknown:
                    raise ValidationError(f"unknown field(s): {', '.join(sorted(unknown))}")
                row = dict(raw)
                # Price exports carry unit_cents; imports take a decimal
                # unit_price. Convert so an export round-trips.
                if entity == "price_items" and "unit_price" not in row and "unit_cents" in row:
                    cents = _convert(row["unit_cents"], "int", "unit_cents")
                    row["unit_price"] = f"{cents // 100}.{cents % 100:02d}"
                converted = {
                    field: _convert(row.get(field), kind, field)
                    for field, kind in spec.items()
                    if field in row or not kind.endswith("?")
                }
                creator(converted)
            except VetoraError as error:
                store.connection.execute("ROLLBACK TO import_row")
                errors.append({"row": index, "error": error.code, "message": error.message})
            else:
                imported += 1
            finally:
                store.connection.execute("RELEASE import_row")
        store.audit(
            actor, "import", entity, 0, f"{imported} imported, {len(errors)} failed", now_iso()
        )
    return {
        "entity": entity,
        "imported": imported,
        "failed": len(errors),
        "errors": errors,
    }
