"""Medicine catalog: SKUs, reorder levels and derived stock totals.

The catalog is network-wide; batches sit at a branch. Totals are
network-wide unless a branch is named, in which case they count only
that site's batches.

Quantities are derived from batches, which only change through the
movement rows in ``vetora.stock``, so the catalog total and the audit
trail cannot disagree. Controlled medicines require a witness different
from the actor on every movement.
"""

from __future__ import annotations

from typing import Any

from vetora.branches import resolve_branch
from vetora.common import (
    audit_now,
    fetch_row,
    insert_or_conflict,
    insert_row,
    now_iso,
    row_dict,
)
from vetora.errors import ValidationError
from vetora.results_branches import Branch
from vetora.store import Store
from vetora.validation import optional_text, require_actor, require_text


def create_medicine(
    store: Store,
    *,
    actor: str,
    sku: str,
    name: str,
    unit: str,
    controlled: bool = False,
    reorder_level: int = 0,
) -> dict[str, Any]:
    actor = require_actor(actor)
    clean_sku = require_text(sku, field="sku", max_length=64).upper()
    clean_name = require_text(name, field="name", max_length=200)
    clean_unit = require_text(unit, field="unit", max_length=32)
    if reorder_level < 0:
        raise ValidationError("reorder level must not be negative")
    with store.transaction():
        medicine_id = insert_or_conflict(
            store,
            "INSERT INTO medicines (sku, name, unit, controlled, reorder_level, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (clean_sku, clean_name, clean_unit, 1 if controlled else 0, reorder_level, now_iso()),
            conflict=f"medicine sku {clean_sku} already exists",
        )
        audit_now(store, actor, "create", "medicine", medicine_id, clean_sku)
    return get_medicine(store, clean_sku)


# The stock aggregate lives once; get and list differ only in filtering.
_MEDICINE_SELECT = (
    "SELECT m.id, m.sku, m.name, m.unit, m.controlled, m.reorder_level, m.created_at,"
    " m.preferred_supplier_id, s.code AS preferred_supplier_code,"
    " COALESCE(SUM(b.quantity_on_hand), 0) AS quantity_on_hand,"
    " COALESCE(SUM(CASE WHEN b.expires_on >= date('now')"
    "              THEN b.quantity_on_hand ELSE 0 END), 0) AS usable_quantity"
    " FROM medicines m LEFT JOIN suppliers s ON s.id = m.preferred_supplier_id"
    " LEFT JOIN medicine_batches b ON b.medicine_id = m.id"
    " AND (? IS NULL OR b.branch_id = ?)"
)


def _medicine_row(row: Any, site: Branch | None = None) -> dict[str, Any]:
    item = row_dict(row)
    item["controlled"] = bool(item["controlled"])
    item["below_reorder_level"] = int(item["usable_quantity"]) <= int(item["reorder_level"])
    item["branch_code"] = site["code"] if site is not None else None
    return item


def get_medicine(store: Store, sku: str, *, branch: str | int | None = None) -> dict[str, Any]:
    clean_sku = require_text(sku, field="sku", max_length=64).upper()
    site = resolve_branch(store, branch) if branch is not None else None
    branch_id = site["id"] if site is not None else None
    row = fetch_row(
        store,
        _MEDICINE_SELECT + " WHERE m.sku = ? GROUP BY m.id",
        (branch_id, branch_id, clean_sku),
        missing=f"medicine {clean_sku} does not exist",
    )
    return _medicine_row(row, site)


def list_medicines(
    store: Store, *, low_stock_only: bool = False, branch: str | int | None = None
) -> list[dict[str, Any]]:
    site = resolve_branch(store, branch) if branch is not None else None
    branch_id = site["id"] if site is not None else None
    rows = store.connection.execute(
        _MEDICINE_SELECT + " GROUP BY m.id ORDER BY m.sku", (branch_id, branch_id)
    ).fetchall()
    medicines = [_medicine_row(row, site) for row in rows]
    if low_stock_only:
        medicines = [item for item in medicines if item["below_reorder_level"]]
    return medicines


def require_witness(medicine: dict[str, Any], actor: str, witness: str | None) -> str | None:
    clean = optional_text(witness, field="witness", max_length=80)
    if medicine["controlled"]:
        if clean is None:
            raise ValidationError(f"{medicine['sku']} is controlled; a witness is required")
        if clean == actor:
            raise ValidationError("the witness must differ from the actor")
    return clean


def ensure_batch(
    store: Store,
    medicine_id: int,
    branch_id: int,
    lot: str,
    expires_on: str,
    where: str = "",
) -> int:
    """The batch for a lot at a branch, created empty on first arrival.

    One lot has one expiry everywhere: a lot already held at the
    branch with a different expiry refuses rather than splitting the
    lot's identity. Shared by manual receipt, branch transfer and
    purchase-order receipt, the three ways stock lands in a batch.
    """
    row = store.connection.execute(
        "SELECT id, expires_on FROM medicine_batches"
        " WHERE medicine_id = ? AND branch_id = ? AND lot = ?",
        (medicine_id, branch_id, lot),
    ).fetchone()
    if row is not None:
        if str(row["expires_on"]) != expires_on:
            raise ValidationError(
                f"lot {lot} already exists{where} with expiry {row['expires_on']},"
                f" not {expires_on}"
            )
        return int(row["id"])
    return insert_row(
        store,
        "INSERT INTO medicine_batches (medicine_id, branch_id, lot, expires_on, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (medicine_id, branch_id, lot, expires_on, now_iso()),
    )
