"""Payments against issued invoices, in integer USD cents.

A payment is refused when it would overpay the balance derived in
``vetora.billing``, and the invoice issuer cannot record payments on
their own invoice (segregation of duties; actor names are attribution,
not authentication - see SECURITY.md).
"""

from __future__ import annotations

from typing import Literal

from vetora.billing import get_invoice
from vetora.common import insert_or_conflict, now_iso
from vetora.errors import InvalidStateError, ValidationError
from vetora.money import format_cents, parse_cents
from vetora.results_finance import Invoice, InvoicePayment
from vetora.store import Store
from vetora.validation import (
    format_instant,
    optional_text,
    parse_instant,
    require_actor,
    require_choice,
    require_text,
)

# Manual methods the CLI offers. "insurance" payments exist too, but
# only as claim payouts recorded through vetora.claim_payouts, so the
# money is always linked to the claim that produced it.
PAYMENT_METHODS = ("cash", "card", "transfer", "other")
ALL_PAYMENT_METHODS = (*PAYMENT_METHODS, "insurance")


def _money_input(
    amount: str, *, noun: str, reference: str | None, paid_at: str | None = None
) -> tuple[int, str | None, str]:
    """Shared exact-money preamble for payments, credits and refunds."""
    cents = parse_cents(amount, field="amount")
    if cents <= 0:
        raise ValidationError(f"{noun} amount must be positive")
    clean_reference = optional_text(reference, field="reference", max_length=120)
    stamp = format_instant(parse_instant(paid_at, field="paid at")) if paid_at else now_iso()
    return cents, clean_reference, stamp


def _require_money_invoice(
    store: Store,
    invoice_id: int,
    *,
    actor: str,
    statuses: tuple[str, ...],
    noun: str,
    segregated_by: Literal["created_by", "issued_by"],
    segregation: str,
) -> Invoice:
    """The status and segregation guards every money movement shares."""
    invoice = get_invoice(store, invoice_id)
    if invoice["status"] not in statuses:
        raise InvalidStateError(
            f"invoice {invoice_id} is {invoice['status']}; {noun} need an issued invoice"
        )
    if invoice[segregated_by] == actor:
        raise InvalidStateError(segregation)
    return invoice


def record_payment(
    store: Store,
    *,
    actor: str,
    invoice_id: int,
    amount: str,
    method: str,
    reference: str | None = None,
    paid_at: str | None = None,
) -> InvoicePayment:
    actor = require_actor(actor)
    require_choice(method, ALL_PAYMENT_METHODS, field="method")
    cents, clean_reference, stamp = _money_input(
        amount, noun="payment", reference=reference, paid_at=paid_at
    )
    with store.transaction():
        invoice = _require_money_invoice(
            store,
            invoice_id,
            actor=actor,
            statuses=("issued", "partially_paid"),
            noun="payments",
            segregated_by="issued_by",
            segregation="segregation of duties: the invoice issuer cannot record its payments",
        )
        if cents > invoice["balance_cents"]:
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
        _refresh_status(store, invoice_id)
        store.audit(
            actor,
            "payment",
            "invoice",
            invoice_id,
            f"payment {payment_id}: {format_cents(cents)}",
            now_iso(),
        )
    return {**get_invoice(store, invoice_id), "payment_id": payment_id}


def _refresh_status(store: Store, invoice_id: int) -> Invoice:
    """Recompute invoice status from the derived balance after money moves.

    The derivation lives in SQL over the ``invoice_totals`` view - the
    same totals every reader sees - so Python never re-derives a
    second copy of the rule. A credit on a paid invoice leaves a
    refundable excess, hence balance <= 0 is ``paid``.
    """
    store.connection.execute(
        "UPDATE invoices SET status = ("
        " SELECT CASE WHEN balance_cents <= 0 THEN 'paid'"
        " WHEN paid_cents - refunded_cents > 0 THEN 'partially_paid'"
        " ELSE 'issued' END FROM invoice_totals WHERE id = ?)"
        " WHERE id = ?",
        (invoice_id, invoice_id),
    )
    return get_invoice(store, invoice_id)


def issue_credit_note(
    store: Store,
    *,
    actor: str,
    invoice_id: int,
    amount: str,
    reason: str,
    reference: str | None = None,
) -> Invoice:
    """Credit part or all of an issued invoice, with a stated reason.

    Credits cannot exceed the invoice total net of earlier credits, and
    the invoice creator cannot credit their own invoice. A credit on a
    paid invoice creates a refundable excess; it never deletes history.
    """
    actor = require_actor(actor)
    clean_reason = require_text(reason, field="credit reason", max_length=500)
    cents, clean_reference, _stamp = _money_input(amount, noun="credit", reference=reference)
    with store.transaction():
        invoice = _require_money_invoice(
            store,
            invoice_id,
            actor=actor,
            statuses=("issued", "partially_paid", "paid"),
            noun="credits",
            segregated_by="created_by",
            segregation="segregation of duties: the invoice creator cannot credit it",
        )
        creditable = invoice["total_cents"] - invoice["credited_cents"]
        if cents > creditable:
            raise ValidationError(
                f"credit {format_cents(cents)} exceeds the creditable"
                f" {format_cents(creditable)}"
            )
        credit_id = insert_or_conflict(
            store,
            "INSERT INTO credit_notes (invoice_id, amount_cents, reason, reference,"
            " created_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (invoice_id, cents, clean_reason, clean_reference, actor, now_iso()),
            conflict=(
                f"credit reference {clean_reference} already exists"
                if clean_reference
                else "credit note conflicts with an existing record"
            ),
        )
        updated = _refresh_status(store, invoice_id)
        store.audit(
            actor,
            "credit_note",
            "invoice",
            invoice_id,
            f"credit {credit_id}: {format_cents(cents)} {clean_reason}",
            now_iso(),
        )
    return updated


def record_refund(
    store: Store,
    *,
    actor: str,
    invoice_id: int,
    amount: str,
    method: str,
    reference: str | None = None,
    paid_at: str | None = None,
) -> Invoice:
    """Refund money the clinic no longer has a claim to.

    A refund is only possible against a refundable excess - payments
    plus credits beyond the invoice total - so refunding can never
    silently reopen a balance the owner still owes.
    """
    actor = require_actor(actor)
    require_choice(method, PAYMENT_METHODS, field="method")
    cents, clean_reference, stamp = _money_input(
        amount, noun="refund", reference=reference, paid_at=paid_at
    )
    with store.transaction():
        invoice = _require_money_invoice(
            store,
            invoice_id,
            actor=actor,
            statuses=("issued", "partially_paid", "paid"),
            noun="refunds",
            segregated_by="issued_by",
            segregation="segregation of duties: the invoice issuer cannot record its refunds",
        )
        excess = (
            invoice["paid_cents"]
            + invoice["credited_cents"]
            - invoice["total_cents"]
            - invoice["refunded_cents"]
        )
        if cents > excess:
            raise ValidationError(
                f"refund {format_cents(cents)} exceeds the refundable"
                f" {format_cents(max(excess, 0))}"
            )
        refund_id = insert_or_conflict(
            store,
            "INSERT INTO refunds (invoice_id, amount_cents, method, reference,"
            " recorded_by, paid_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (invoice_id, cents, method, clean_reference, actor, stamp, now_iso()),
            conflict=(
                f"refund reference {clean_reference} already exists"
                if clean_reference
                else "refund conflicts with an existing record"
            ),
        )
        updated = _refresh_status(store, invoice_id)
        store.audit(
            actor,
            "refund",
            "invoice",
            invoice_id,
            f"refund {refund_id}: {format_cents(cents)}",
            now_iso(),
        )
    return updated
