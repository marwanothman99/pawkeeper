"""Suppliers: the reference data purchase orders are placed with.

A supplier is identified by a short unique code and carries the
contact details and lead time (in days) the reorder report plans
around. Deactivating a supplier refuses while it still has open
purchase orders, so an order never points at a supplier the clinic
has stopped using mid-flight. A medicine's preferred supplier is set
here too: it is the link reorder generation groups by, and it must
name an active supplier.
"""

from __future__ import annotations

import re

from vetora.common import (
    audit_now,
    fetch_result,
    fetch_results,
    insert_or_conflict,
    mutation,
    now_iso,
)
from vetora.errors import InvalidStateError, ValidationError
from vetora.inventory import get_medicine
from vetora.results_inventory import Medicine
from vetora.results_procurement import Supplier, supplier_from_row
from vetora.store import Store
from vetora.validation import (
    optional_phone,
    require_actor,
    require_bounded_int,
    require_email,
    require_text,
)

_SUPPLIER_CODE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{0,31}$")
_SUPPLIER_SELECT = (
    "SELECT id, code, name, email, phone, lead_time_days, active, created_at FROM suppliers"
)


def _clean_supplier_code(code: str) -> str:
    cleaned = require_text(code, field="supplier code", max_length=32).upper()
    if not _SUPPLIER_CODE.match(cleaned):
        raise ValidationError(
            "supplier code must be 1-32 letters, digits, hyphens or underscores,"
            f" starting with a letter or digit, got {code!r}"
        )
    return cleaned


def create_supplier(
    store: Store,
    *,
    actor: str,
    code: str,
    name: str,
    email: str | None = None,
    phone: str | None = None,
    lead_time_days: int | None = 0,
    active: bool | None = None,
) -> Supplier:
    with mutation(store, actor) as actor:
        clean_code = _clean_supplier_code(code)
        lead = require_bounded_int(
            0 if lead_time_days is None else lead_time_days,
            field="lead time days",
            minimum=0,
            maximum=365,
        )
        values = (
            clean_code,
            require_text(name, field="supplier name", max_length=200),
            require_email(email, field="supplier email") if email else None,
            optional_phone(phone, field="supplier phone"),
            lead,
            0 if active is False else 1,
            now_iso(),
        )
        supplier_id = insert_or_conflict(
            store,
            "INSERT INTO suppliers (code, name, email, phone, lead_time_days, active, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            values,
            conflict=f"supplier code {clean_code} already exists",
        )
        audit_now(store, actor, "create", "supplier", supplier_id, clean_code)
    return get_supplier(store, clean_code)


def get_supplier(store: Store, code: str) -> Supplier:
    clean_code = _clean_supplier_code(code)
    return fetch_result(
        store,
        _SUPPLIER_SELECT + " WHERE code = ?",
        (clean_code,),
        missing=f"supplier {clean_code} does not exist",
        convert=supplier_from_row,
    )


def require_active_supplier(store: Store, code: str) -> Supplier:
    supplier = get_supplier(store, code)
    if not supplier["active"]:
        raise InvalidStateError(f"supplier {supplier['code']} is inactive")
    return supplier


def list_suppliers(store: Store, *, active_only: bool = False) -> list[Supplier]:
    return fetch_results(
        store,
        _SUPPLIER_SELECT + " WHERE (? = 0 OR active = 1) ORDER BY code",
        (1 if active_only else 0,),
        convert=supplier_from_row,
    )


def deactivate_supplier(store: Store, *, actor: str, code: str) -> Supplier:
    with mutation(store, actor) as actor:
        supplier = get_supplier(store, code)
        if not supplier["active"]:
            raise InvalidStateError(f"supplier {supplier['code']} is already inactive")
        open_orders = int(
            store.connection.execute(
                "SELECT COUNT(*) FROM purchase_orders WHERE supplier_id = ?"
                " AND status IN ('draft', 'submitted', 'approved', 'partially_received')",
                (supplier["id"],),
            ).fetchone()[0]
        )
        if open_orders:
            raise InvalidStateError(
                f"supplier {supplier['code']} still has {open_orders} open purchase order(s);"
                " finish or cancel them before deactivating"
            )
        store.connection.execute("UPDATE suppliers SET active = 0 WHERE id = ?", (supplier["id"],))
        audit_now(store, actor, "deactivate", "supplier", supplier["id"], supplier["code"])
    return get_supplier(store, code)


def set_medicine_supplier(
    store: Store, *, actor: str, sku: str, supplier: str | None = None, clear: bool = False
) -> Medicine:
    """Point a medicine at its preferred supplier, or clear the link."""
    actor = require_actor(actor)
    if clear == (supplier is not None):
        raise ValidationError("give --supplier CODE or --clear, exactly one")
    with store.transaction():
        medicine = get_medicine(store, sku)
        chosen = require_active_supplier(store, supplier) if supplier is not None else None
        store.connection.execute(
            "UPDATE medicines SET preferred_supplier_id = ? WHERE id = ?",
            (chosen["id"] if chosen else None, medicine["id"]),
        )
        audit_now(
            store,
            actor,
            "set_supplier",
            "medicine",
            medicine["id"],
            chosen["code"] if chosen else "cleared",
        )
    return get_medicine(store, sku)
