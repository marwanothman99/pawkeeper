"""Import: CSV/JSON rows into domain creators, one savepoint per row.

A bad row is reported with its typed error and skipped, good rows
commit, and the result is reported as partial (exit 1) rather than
dressed as success. Unknown fields in an import row refuse that row;
nothing is silently ignored. Export lives in ``vetora.transfer``.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from vetora.boarding import create_kennel
from vetora.branches import create_branch
from vetora.common import (
    audit_now,
    mutation,
)
from vetora.communications import set_owner_preferences
from vetora.errors import ValidationError, VetoraError
from vetora.hospital import create_ward_cage
from vetora.inventory import create_medicine
from vetora.prices import create_price_item
from vetora.procurement_suppliers import create_supplier
from vetora.registry import create_animal, create_owner, create_room, create_staff
from vetora.services import create_service_area, create_service_package
from vetora.store import Store
from vetora.surgery_procedures import create_procedure
from vetora.transfer import EXPORT_FORMATS
from vetora.transfer_files import read_bounded_text
from vetora.validation import require_choice
from vetora.wellness import add_protocol_item, create_protocol

# Import specifications: field -> converter kind. Anything not listed
# (besides an exported ``id``/``created_at``, which are ignored on the
# way back in) refuses the row.
_IMPORT_SPECS: dict[str, dict[str, str]] = {
    "branches": {
        "code": "text",
        "name": "text",
        "address": "text?",
        "timezone": "text?",
        "status": "text?",
        "rota_enforced": "bool?",
    },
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
    "staff": {
        "branch_id": "int?",
        "full_name": "text",
        "role": "text",
        "email": "text",
        "active": "bool?",
    },
    "rooms": {"branch_id": "int?", "name": "text", "kind": "text"},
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
    "surgery_procedures": {
        "code": "text",
        "name": "text",
        "typical_duration_minutes": "int",
        "price_code": "text?",
        "active": "bool?",
    },
    "kennels": {
        "branch_id": "int?",
        "name": "text",
        "capacity": "int",
        "max_weight_grams": "int?",
        "isolation": "bool",
    },
    "service_areas": {
        "branch_id": "int?",
        "name": "text",
        "kind": "text",
        "capacity": "int",
        "max_weight_grams": "int?",
        "active": "bool",
    },
    "owner_preferences": {
        "owner_id": "int",
        "preferred_channel": "text",
        "language": "text",
        "marketing_opt_in": "bool",
        "appointment_reminders": "bool",
        "lab_notifications": "bool",
        "quiet_hours_start": "text?",
        "quiet_hours_end": "text?",
    },
    "suppliers": {
        "code": "text",
        "name": "text",
        "email": "text?",
        "phone": "text?",
        "lead_time_days": "int?",
        "active": "bool?",
    },
    "screening_protocols": {
        "code": "text",
        "name": "text",
        "species": "text",
        "life_stage": "text",
        "interval_days": "int",
        "active": "bool?",
    },
    "protocol_items": {
        "protocol_id": "int",
        "kind": "text",
        "label": "text",
        "required": "bool",
    },
    "ward_cages": {
        "branch_id": "int?",
        "name": "text",
        "kind": "text",
        "capacity": "int",
        "max_weight_grams": "int?",
        "active": "bool?",
    },
    "service_packages": {
        "code": "text",
        "name": "text",
        "kind": "text",
        "sessions_total": "int",
        "price_code": "text?",
        "validity_days": "int",
        "active": "bool",
    },
}
# Export-only fields: row ids and creation stamps are regenerated on
# import, and unit_cents is converted to unit_price above. Everything
# else an export carries (including active) round-trips.
# is_main/deactivated_at describe the seeded main branch and a
# deactivation moment; neither is recreated by importing a branch row.
_IGNORED_FIELDS = {
    "id",
    "created_at",
    "unit_cents",
    "is_main",
    "deactivated_at",
    "updated_by",
    "updated_at",
    "preferred_supplier_id",
    "created_by",
}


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


def _with_branch(row: dict[str, Any]) -> dict[str, Any]:
    """Exported rows carry ``branch_id``; domain creators take ``branch``."""
    translated = dict(row)
    translated["branch"] = translated.pop("branch_id", None)
    return translated


def _creators(store: Store, actor: str) -> dict[str, Callable[[dict[str, Any]], Any]]:
    return {
        "branches": lambda row: create_branch(
            store,
            actor=actor,
            code=row["code"],
            name=row["name"],
            address=row.get("address"),
            timezone=row.get("timezone") or "UTC",
            status=row.get("status") or "active",
            rota_enforced=bool(row.get("rota_enforced")),
        ),
        "owners": lambda row: create_owner(store, actor=actor, **row),
        "animals": lambda row: create_animal(store, actor=actor, **row),
        "staff": lambda row: create_staff(store, actor=actor, **_with_branch(row)),
        "rooms": lambda row: create_room(store, actor=actor, **_with_branch(row)),
        "price_items": lambda row: create_price_item(store, actor=actor, **row),
        "medicines": lambda row: create_medicine(store, actor=actor, **row),
        "kennels": lambda row: create_kennel(store, actor=actor, **_with_branch(row)),
        "surgery_procedures": lambda row: create_procedure(store, actor=actor, **row),
        "service_areas": lambda row: create_service_area(store, actor=actor, **_with_branch(row)),
        "service_packages": lambda row: create_service_package(store, actor=actor, **row),
        "owner_preferences": lambda row: set_owner_preferences(store, actor=actor, **row),
        "suppliers": lambda row: create_supplier(store, actor=actor, **row),
        "screening_protocols": lambda row: create_protocol(
            store,
            actor=actor,
            code=row["code"],
            name=row["name"],
            species=row["species"],
            life_stage=row["life_stage"],
            interval_days=row["interval_days"],
            active=bool(row.get("active", True)),
        ),
        "protocol_items": lambda row: add_protocol_item(store, actor=actor, **row),
        "ward_cages": lambda row: create_ward_cage(
            store, actor=actor, **{**_with_branch(row), "active": bool(row.get("active", True))}
        ),
    }


MAX_IMPORT_BYTES = 10_000_000


def _read_rows(path: Path, import_format: str) -> list[dict[str, Any]]:
    require_choice(import_format, EXPORT_FORMATS, field="format", include_value=False)
    text = read_bounded_text(path, limit=MAX_IMPORT_BYTES)
    if import_format == "json":
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValidationError(f"{path} is not valid JSON: {exc}") from exc
        if not isinstance(parsed, list) or not all(isinstance(row, dict) for row in parsed):
            raise ValidationError("JSON import must be a list of objects")
        return parsed
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        raise ValidationError(f"{path} has no CSV header row")
    rows = []
    for row in reader:
        if None in row:
            raise ValidationError("a CSV row has more fields than the header")
        rows.append({key: _unneutralise(value) for key, value in row.items()})
    return rows


def _unneutralise(value: Any) -> Any:
    """Undo csv_cell's apostrophe so an exported CSV round-trips exactly."""
    if isinstance(value, str) and value[:1] == "'":
        stripped = value[1:].lstrip(" \t")
        if stripped[:1] in ("=", "+", "-", "@") or value[1:2] in ("\t", "\r"):
            return value[1:]
    return value


def import_entity(
    store: Store, *, actor: str, entity: str, import_format: str, in_path: str
) -> dict[str, Any]:
    with mutation(store, actor) as actor:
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
        audit_now(store, actor, "import", entity, 0, f"{imported} imported, {len(errors)} failed")
    return {
        "entity": entity,
        "imported": imported,
        "failed": len(errors),
        "errors": errors,
    }
