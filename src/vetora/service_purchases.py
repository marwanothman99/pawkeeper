"""Package purchases: prepaid grooming/daycare sessions per animal.

Buying derives the expiry from the package validity (counting the
purchase day). A session is spent only when a booking against the
purchase completes, and pending bookings reserve their session at
booking time (see ``vetora.service_bookings``), so a purchase can
never be over-committed. Cancelling an unused purchase is a
refund-shaped act, so the actor who sold it cannot cancel it
(segregation of duties, as with invoices).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from vetora.common import now_iso, row_dict
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.registry import get_animal
from vetora.services import get_service_package
from vetora.store import Store
from vetora.validation import parse_date, require_actor, require_choice, require_positive_id

PURCHASE_STATUSES = ("active", "exhausted", "expired", "cancelled")

_PURCHASE_SELECT = (
    "SELECT p.id, p.animal_id, a.name AS animal_name, a.owner_id,"
    " p.package_id, pk.code AS package_code, pk.name AS package_name,"
    " pk.kind, pk.sessions_total, p.purchased_on, p.expires_on,"
    " p.sessions_used, p.status, p.created_by, p.created_at"
    " FROM package_purchases p JOIN animals a ON a.id = p.animal_id"
    " JOIN service_packages pk ON pk.id = p.package_id"
)


def _purchase_row(row: Any) -> dict[str, Any]:
    purchase = row_dict(row)
    purchase["sessions_remaining"] = int(purchase["sessions_total"]) - int(
        purchase["sessions_used"]
    )
    return purchase


def buy_package(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    package_code: str,
    purchased_on: str | None = None,
) -> dict[str, Any]:
    """Sell a package to an animal; expiry counts the purchase day."""
    actor = require_actor(actor)
    bought = (
        parse_date(purchased_on, field="purchased on")
        if purchased_on
        else datetime.now(timezone.utc).date()
    )
    with store.transaction():
        get_animal(store, animal_id)
        package = get_service_package(store, package_code)
        if not package["active"]:
            raise InvalidStateError(f"package {package['code']} is inactive")
        expires = bought + timedelta(days=int(package["validity_days"]) - 1)
        cursor = store.connection.execute(
            "INSERT INTO package_purchases (animal_id, package_id, purchased_on,"
            " expires_on, sessions_used, status, created_by, created_at)"
            " VALUES (?, ?, ?, ?, 0, 'active', ?, ?)",
            (animal_id, package["id"], bought.isoformat(), expires.isoformat(), actor, now_iso()),
        )
        purchase_id = int(cursor.lastrowid or 0)
        store.audit(actor, "buy", "package_purchase", purchase_id, str(package["code"]), now_iso())
    return get_package_purchase(store, purchase_id)


def get_package_purchase(store: Store, purchase_id: int) -> dict[str, Any]:
    require_positive_id(purchase_id, field="package purchase id")
    row = store.connection.execute(_PURCHASE_SELECT + " WHERE p.id = ?", (purchase_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"package purchase {purchase_id} does not exist")
    return _purchase_row(row)


def list_package_purchases(
    store: Store,
    *,
    animal_id: int | None = None,
    status: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    require_choice(status, PURCHASE_STATUSES, field="status")
    if limit <= 0:
        raise ValidationError("limit must be positive")
    rows = store.connection.execute(
        _PURCHASE_SELECT + " WHERE (? IS NULL OR p.animal_id = ?)"
        " AND (? IS NULL OR p.status = ?) ORDER BY p.expires_on, p.id LIMIT ?",
        (animal_id, animal_id, status, status, limit),
    ).fetchall()
    return [_purchase_row(row) for row in rows]


def cancel_package_purchase(store: Store, *, actor: str, purchase_id: int) -> dict[str, Any]:
    """Cancel an unused purchase; the seller cannot cancel their sale."""
    actor = require_actor(actor)
    with store.transaction():
        purchase = get_package_purchase(store, purchase_id)
        if purchase["created_by"] == actor:
            raise InvalidStateError(
                "segregation of duties: the actor who sold a package cannot cancel it"
            )
        if purchase["status"] != "active":
            raise InvalidStateError(
                f"package purchase {purchase_id} is {purchase['status']};"
                " only an active purchase can be cancelled"
            )
        if int(purchase["sessions_used"]) > 0:
            raise InvalidStateError(
                f"package purchase {purchase_id} has {purchase['sessions_used']}"
                " session(s) used; a partly used package cannot be cancelled"
            )
        pending = store.connection.execute(
            "SELECT COUNT(*) FROM service_bookings WHERE package_purchase_id = ?"
            " AND status IN ('booked', 'checked_in')",
            (purchase_id,),
        ).fetchone()[0]
        if int(pending):
            raise InvalidStateError(
                f"package purchase {purchase_id} still has {pending} pending"
                " booking(s); cancel those first"
            )
        store.connection.execute(
            "UPDATE package_purchases SET status = 'cancelled' WHERE id = ?", (purchase_id,)
        )
        store.audit(actor, "cancel", "package_purchase", purchase_id, "", now_iso())
    return get_package_purchase(store, purchase_id)


def expire_package_purchases(store: Store, *, actor: str, as_of: str) -> dict[str, Any]:
    """Sweep active purchases whose expiry has passed by ``as_of``."""
    actor = require_actor(actor)
    cutoff = parse_date(as_of, field="as of")
    with store.transaction():
        rows = store.connection.execute(
            "SELECT id FROM package_purchases WHERE status = 'active'"
            " AND expires_on < ? ORDER BY id",
            (cutoff.isoformat(),),
        ).fetchall()
        ids = [int(row[0]) for row in rows]
        for purchase_id in ids:
            store.connection.execute(
                "UPDATE package_purchases SET status = 'expired' WHERE id = ?",
                (purchase_id,),
            )
            store.audit(actor, "expire", "package_purchase", purchase_id, as_of, now_iso())
    return {"as_of": cutoff.isoformat(), "expired": len(ids), "purchase_ids": ids}


def reserve_purchase_session(
    store: Store,
    *,
    purchase_id: int,
    animal_id: int,
    area: dict[str, Any],
    starts_on: str,
) -> None:
    """Validate a purchase for a new booking and reserve its session."""
    purchase = get_package_purchase(store, purchase_id)
    if int(purchase["animal_id"]) != animal_id:
        raise ValidationError(
            f"package purchase {purchase_id} belongs to animal"
            f" {purchase['animal_id']}, not animal {animal_id}"
        )
    if purchase["kind"] != area["kind"]:
        raise ValidationError(
            f"package {purchase['package_code']} is for {purchase['kind']}"
            f" but area {area['name']} is {area['kind']}"
        )
    if purchase["status"] != "active":
        raise InvalidStateError(
            f"package purchase {purchase_id} is {purchase['status']}"
            " and cannot take new bookings"
        )
    if starts_on < str(purchase["purchased_on"]):
        raise ValidationError(
            f"booking starts {starts_on}, before the package was"
            f" purchased on {purchase['purchased_on']}"
        )
    if starts_on > str(purchase["expires_on"]):
        raise InvalidStateError(
            f"package purchase {purchase_id} expired on"
            f" {purchase['expires_on']}; booking starts {starts_on}"
        )
    pending = store.connection.execute(
        "SELECT COUNT(*) FROM service_bookings WHERE package_purchase_id = ?"
        " AND status IN ('booked', 'checked_in')",
        (purchase_id,),
    ).fetchone()[0]
    committed = int(purchase["sessions_used"]) + int(pending)
    if committed >= int(purchase["sessions_total"]):
        raise InvalidStateError(
            f"package purchase {purchase_id} has no sessions left"
            f" ({committed} of {purchase['sessions_total']} used or reserved)"
        )


def consume_purchase_session(store: Store, booking: dict[str, Any]) -> None:
    """Spend the reserved session, exactly once, on completion."""
    purchase_id = booking["package_purchase_id"]
    if purchase_id is None:
        return
    purchase = get_package_purchase(store, int(purchase_id))
    if purchase["status"] in ("cancelled", "exhausted"):
        raise InvalidStateError(
            f"package purchase {purchase_id} is {purchase['status']}" " and cannot spend a session"
        )
    used = int(purchase["sessions_used"]) + 1
    if used > int(purchase["sessions_total"]):  # pragma: no cover - reserved at booking
        raise InvalidStateError(f"package purchase {purchase_id} has no sessions left to spend")
    status = "exhausted" if used == int(purchase["sessions_total"]) else purchase["status"]
    store.connection.execute(
        "UPDATE package_purchases SET sessions_used = ?, status = ? WHERE id = ?",
        (used, status, purchase_id),
    )
