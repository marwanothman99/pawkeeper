"""The price list: named, coded charges in integer USD cents.

Codes are upper-cased and unique; deactivating a code keeps history
intact while refusing new invoice lines against it.
"""

from __future__ import annotations

from vetora.common import (
    audit_now,
    fetch_result,
    fetch_results,
    insert_or_conflict,
    now_iso,
)
from vetora.errors import InvalidStateError, ValidationError
from vetora.money import parse_cents, require_non_negative
from vetora.results_finance import PriceItem, price_item_from_row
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
) -> PriceItem:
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
        audit_now(store, actor, "create", "price_item", item_id, clean_code)
    return get_price_item(store, clean_code)


def get_price_item(store: Store, code: str) -> PriceItem:
    clean_code = require_text(code, field="price code", max_length=64).upper()
    return fetch_result(
        store,
        "SELECT id, code, name, unit_cents, active, created_at FROM price_items WHERE code = ?",
        (clean_code,),
        missing=f"price code {clean_code} does not exist",
        convert=price_item_from_row,
    )


def require_active_price_item(store: Store, code: str) -> PriceItem:
    """The one active-price check, shared by billing and care plans."""
    item = get_price_item(store, code)
    if not item["active"]:
        raise InvalidStateError(f"price code {item['code']} is inactive")
    return item


def active_price_code(store: Store, code: str | None) -> str | None:
    """The cleaned code of an optional price link, or ``None``.

    The optional-price-code shape care plans, anaesthesia plans,
    dental treatments, service packages and surgery procedures each
    repeated: no code stays no code, a named code must be active.
    """
    return require_active_price_item(store, code)["code"] if code else None


def resolve_charge_line(
    store: Store,
    *,
    description: str | None,
    price_code: str | None,
    unit_price: str | None,
) -> tuple[str | None, str, int]:
    """Resolve one charge line to ``(price_code, description, cents)``.

    The line-pricing rule invoice lines and estimate lines share: a
    price code snapshots the list price (and the list name when no
    description is given) and refuses a second unit price beside it;
    without a code the caller must name both description and unit
    price. Money stays integer cents, parsed exactly.
    """
    if price_code is not None:
        item = require_active_price_item(store, price_code)
        if unit_price is not None:
            raise ValidationError("give a price code or a unit price, not both")
        return (
            item["code"],
            require_text(description or item["name"], field="description", max_length=500),
            item["unit_cents"],
        )
    if description is None or unit_price is None:
        raise ValidationError("a line needs a price code, or description and unit price")
    cents = require_non_negative(parse_cents(unit_price, field="unit price"), field="unit price")
    return None, require_text(description, field="description", max_length=500), cents


def list_price_items(store: Store, *, active_only: bool = False) -> list[PriceItem]:
    return fetch_results(
        store,
        "SELECT id, code, name, unit_cents, active, created_at FROM price_items"
        " WHERE (? = 0 OR active = 1) ORDER BY code",
        (1 if active_only else 0,),
        convert=price_item_from_row,
    )


def deactivate_price_item(store: Store, *, actor: str, code: str) -> PriceItem:
    actor = require_actor(actor)
    with store.transaction():
        item = get_price_item(store, code)
        if not item["active"]:
            raise InvalidStateError(f"price code {item['code']} is already inactive")
        store.connection.execute("UPDATE price_items SET active = 0 WHERE id = ?", (item["id"],))
        audit_now(store, actor, "deactivate", "price_item", item["id"], item["code"])
    return get_price_item(store, code)
