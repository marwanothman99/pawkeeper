"""Invoice drafts built from clinical and boarding activity.

Both builders refuse rather than silently under-bill: a completed
treatment without a price code stops the visit draft, and a boarding
stay can be invoiced exactly once.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from vetora.billing import add_invoice_line, create_invoice, invoice_detail
from vetora.boarding import get_stay
from vetora.clinical import get_visit
from vetora.common import now_iso
from vetora.errors import ConflictError, InvalidStateError, ValidationError
from vetora.store import Store
from vetora.validation import parse_instant, require_actor


def invoice_from_visit(
    store: Store, *, actor: str, visit_id: int, discount: str = "0", tax_rate_bps: int = 0
) -> dict[str, Any]:
    """Draft an invoice from a visit's completed, priced treatments.

    A completed treatment without a price code refuses the whole draft
    rather than being silently left off the bill.
    """
    actor = require_actor(actor)
    with store.transaction():
        visit = get_visit(store, visit_id)
        treatments = store.connection.execute(
            "SELECT description, price_code, quantity FROM treatments"
            " WHERE visit_id = ? AND status = 'done' ORDER BY id",
            (visit_id,),
        ).fetchall()
        if not treatments:
            raise InvalidStateError(f"visit {visit_id} has no completed treatments to bill")
        unpriced = [str(row["description"]) for row in treatments if not row["price_code"]]
        if unpriced:
            raise InvalidStateError(
                "completed treatments without a price code cannot be billed: " + "; ".join(unpriced)
            )
        invoice = create_invoice(
            store, actor=actor, visit_id=visit_id, discount=discount, tax_rate_bps=tax_rate_bps
        )
        for row in treatments:
            add_invoice_line(
                store,
                actor=actor,
                invoice_id=int(invoice["id"]),
                price_code=str(row["price_code"]),
                description=str(row["description"]),
                quantity=int(row["quantity"]),
            )
        store.audit(actor, "from_visit", "invoice", int(invoice["id"]), str(visit["id"]), now_iso())
    return invoice_detail(store, int(invoice["id"]))


def invoice_from_boarding(
    store: Store,
    *,
    actor: str,
    stay_id: int,
    price_code: str | None = None,
    unit_price: str | None = None,
    discount: str = "0",
    tax_rate_bps: int = 0,
) -> dict[str, Any]:
    """Draft an invoice for a boarding stay, priced per night.

    Nights are whole UTC calendar nights between the stay dates, at
    least one. A stay can be invoiced once; a second draft for the same
    stay conflicts instead of double-billing the owner.
    """
    actor = require_actor(actor)
    if (price_code is None) == (unit_price is None):
        raise ValidationError("give exactly one of a price code or a nightly unit price")
    with store.transaction():
        stay = get_stay(store, stay_id)
        if stay["status"] == "cancelled":
            raise InvalidStateError(f"boarding stay {stay_id} is cancelled and cannot be billed")
        start = parse_instant(str(stay["starts_at"]), field="starts at")
        end = parse_instant(str(stay["ends_at"]), field="ends at")
        nights = max(1, (end.date() - start.date()).days)
        invoice = create_invoice(
            store,
            actor=actor,
            owner_id=int(stay["owner_id"]),
            discount=discount,
            tax_rate_bps=tax_rate_bps,
        )
        invoice_id = int(invoice["id"])
        try:
            store.connection.execute(
                "UPDATE invoices SET boarding_stay_id = ? WHERE id = ?",
                (stay_id, invoice_id),
            )
        except sqlite3.IntegrityError as exc:
            raise ConflictError(f"boarding stay {stay_id} already has an invoice") from exc
        add_invoice_line(
            store,
            actor=actor,
            invoice_id=invoice_id,
            price_code=price_code,
            description=(
                f"Boarding {stay['animal_name']} in {stay['kennel_name']}"
                f" ({nights} night{'s' if nights != 1 else ''})"
            ),
            quantity=nights,
            unit_price=unit_price,
        )
        store.audit(actor, "from_boarding", "invoice", invoice_id, str(stay_id), now_iso())
    return invoice_detail(store, invoice_id)
