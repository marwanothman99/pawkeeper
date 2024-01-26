"""The surgery procedure catalogue: coded operations and typical length.

A procedure optionally links a price-list code, which is what the
surgery invoice draft charges; deactivating a procedure keeps its
history while refusing new cases against it.
"""

from __future__ import annotations

from typing import Any

from vetora.common import insert_or_conflict, now_iso, row_dict
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.prices import require_active_price_item
from vetora.scheduling import MAX_MINUTES, MIN_MINUTES
from vetora.store import Store
from vetora.validation import require_actor, require_text


def create_procedure(
    store: Store,
    *,
    actor: str,
    code: str,
    name: str,
    typical_duration_minutes: int,
    price_code: str | None = None,
    active: bool | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    clean_code = require_text(code, field="procedure code", max_length=64).upper()
    clean_name = require_text(name, field="procedure name", max_length=200)
    if not MIN_MINUTES <= typical_duration_minutes <= MAX_MINUTES:
        raise ValidationError(
            f"typical duration must be between {MIN_MINUTES} and {MAX_MINUTES} minutes"
        )
    with store.transaction():
        clean_price = (
            str(require_active_price_item(store, price_code)["code"]) if price_code else None
        )
        procedure_id = insert_or_conflict(
            store,
            "INSERT INTO surgery_procedures (code, name, typical_duration_minutes,"
            " price_code, active, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                clean_code,
                clean_name,
                typical_duration_minutes,
                clean_price,
                0 if active is False else 1,
                now_iso(),
            ),
            conflict=f"procedure code {clean_code} already exists",
        )
        store.audit(actor, "create", "surgery_procedure", procedure_id, clean_code, now_iso())
    return get_procedure(store, clean_code)


def get_procedure(store: Store, code: str) -> dict[str, Any]:
    clean_code = require_text(code, field="procedure code", max_length=64).upper()
    row = store.connection.execute(
        "SELECT id, code, name, typical_duration_minutes, price_code, active, created_at"
        " FROM surgery_procedures WHERE code = ?",
        (clean_code,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"procedure {clean_code} does not exist")
    result = row_dict(row)
    result["active"] = bool(result["active"])
    return result


def list_procedures(store: Store, *, active_only: bool = False) -> list[dict[str, Any]]:
    rows = store.connection.execute(
        "SELECT id, code, name, typical_duration_minutes, price_code, active, created_at"
        " FROM surgery_procedures WHERE (? = 0 OR active = 1) ORDER BY code",
        (1 if active_only else 0,),
    ).fetchall()
    procedures = []
    for row in rows:
        item = row_dict(row)
        item["active"] = bool(item["active"])
        procedures.append(item)
    return procedures


def deactivate_procedure(store: Store, *, actor: str, code: str) -> dict[str, Any]:
    actor = require_actor(actor)
    with store.transaction():
        procedure = get_procedure(store, code)
        if not procedure["active"]:
            raise InvalidStateError(f"procedure {procedure['code']} is already inactive")
        store.connection.execute(
            "UPDATE surgery_procedures SET active = 0 WHERE id = ?", (procedure["id"],)
        )
        store.audit(actor, "deactivate", "surgery_procedure", int(procedure["id"]), code, now_iso())
    return get_procedure(store, code)
