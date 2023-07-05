"""The price list: named, coded charges in integer USD cents.

Codes are upper-cased and unique; deactivating a code keeps history
intact while refusing new invoice lines against it.
"""

from __future__ import annotations

from typing import Any

from vetora.common import insert_or_conflict, now_iso, row_dict
from vetora.errors import InvalidStateError, NotFoundError
from vetora.money import format_cents, parse_cents, require_non_negative
from vetora.store import Store
from vetora.validation import require_actor, require_text


def create_price_item(
    store: Store,
    *,
    actor: str,
    code: str,
    name: str,
    unit_price: str,
    active: bool | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    clean_code = require_text(code, field="price code", max_length=64).upper()
    clean_name = require_text(name, field="name", max_length=200)
    cents = require_non_negative(parse_cents(unit_price, field="unit price"), field="unit price")
    with store.transaction():
        item_id = insert_or_conflict(
            store,
            "INSERT INTO price_items (code, name, unit_cents, active, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (clean_code, clean_name, cents, 0 if active is False else 1, now_iso()),
            conflict=f"price code {clean_code} already exists",
        )
        store.audit(actor, "create", "price_item", item_id, clean_code, now_iso())
    return get_price_item(store, clean_code)


def get_price_item(store: Store, code: str) -> dict[str, Any]:
    clean_code = require_text(code, field="price code", max_length=64).upper()
    row = store.connection.execute(
        "SELECT id, code, name, unit_cents, active, created_at FROM price_items WHERE code = ?",
        (clean_code,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"price code {clean_code} does not exist")
    result = row_dict(row)
    result["active"] = bool(result["active"])
    result["unit_price"] = format_cents(int(result["unit_cents"]))
    return result


def require_active_price_item(store: Store, code: str) -> dict[str, Any]:
    """The one active-price check, shared by billing and care plans."""
    item = get_price_item(store, code)
    if not item["active"]:
        raise InvalidStateError(f"price code {item['code']} is inactive")
    return item


def list_price_items(store: Store, *, active_only: bool = False) -> list[dict[str, Any]]:
    rows = store.connection.execute(
        "SELECT id, code, name, unit_cents, active, created_at FROM price_items"
        " WHERE (? = 0 OR active = 1) ORDER BY code",
        (1 if active_only else 0,),
    ).fetchall()
    items = []
    for row in rows:
        item = row_dict(row)
        item["active"] = bool(item["active"])
        item["unit_price"] = format_cents(int(item["unit_cents"]))
        items.append(item)
    return items


def deactivate_price_item(store: Store, *, actor: str, code: str) -> dict[str, Any]:
    actor = require_actor(actor)
    with store.transaction():
        item = get_price_item(store, code)
        if not item["active"]:
            raise InvalidStateError(f"price code {item['code']} is already inactive")
        store.connection.execute("UPDATE price_items SET active = 0 WHERE id = ?", (item["id"],))
        store.audit(
            actor, "deactivate", "price_item", int(item["id"]), str(item["code"]), now_iso()
        )
    return get_price_item(store, code)
