"""Payments against issued invoices, in integer USD cents.

A payment is refused when it would overpay the balance derived in
``vetora.billing``, and the invoice issuer cannot record payments on
their own invoice (segregation of duties; actor names are attribution,
not authentication - see SECURITY.md).
"""

from __future__ import annotations

from typing import Any

from vetora.billing import get_invoice
from vetora.common import insert_or_conflict, now_iso
from vetora.errors import InvalidStateError, ValidationError
from vetora.money import format_cents, parse_cents
from vetora.store import Store
from vetora.validation import format_instant, optional_text, parse_instant, require_actor

PAYMENT_METHODS = ("cash", "card", "transfer", "other")


def record_payment(
    store: Store,
    *,
    actor: str,
    invoice_id: int,
    amount: str,
    method: str,
    reference: str | None = None,
    paid_at: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    if method not in PAYMENT_METHODS:
        raise ValidationError(f"method must be one of {', '.join(PAYMENT_METHODS)}, got {method!r}")
    cents = parse_cents(amount, field="amount")
    if cents <= 0:
        raise ValidationError("payment amount must be positive")
    clean_reference = optional_text(reference, field="reference", max_length=120)
    stamp = format_instant(parse_instant(paid_at, field="paid at")) if paid_at else now_iso()
    with store.transaction():
        invoice = get_invoice(store, invoice_id)
        if invoice["status"] not in ("issued", "partially_paid"):
            raise InvalidStateError(
                f"invoice {invoice_id} is {invoice['status']}; payments need an issued invoice"
            )
        if invoice["issued_by"] == actor:
            raise InvalidStateError(
                "segregation of duties: the invoice issuer cannot record its payments"
            )
        if cents > int(invoice["balance_cents"]):
            raise ValidationError(
                f"payment {format_cents(cents)} exceeds the balance {invoice['balance']}"
            )
        payment_id = insert_or_conflict(
            store,
            "INSERT INTO payments (invoice_id, amount_cents, method, reference,"
            " recorded_by, paid_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (invoice_id, cents, method, clean_reference, actor, stamp, now_iso()),
            conflict=(
                f"payment reference {clean_reference} already exists"
                if clean_reference
                else "payment conflicts with an existing record"
            ),
        )
        updated = get_invoice(store, invoice_id)
        new_status = "paid" if int(updated["balance_cents"]) == 0 else "partially_paid"
        store.connection.execute(
            "UPDATE invoices SET status = ? WHERE id = ?", (new_status, invoice_id)
        )
        store.audit(
            actor,
            "payment",
            "invoice",
            invoice_id,
            f"payment {payment_id}: {format_cents(cents)}",
            now_iso(),
        )
    return get_invoice(store, invoice_id)
