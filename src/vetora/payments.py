"""Payments against issued invoices, in integer USD cents.

A payment is refused when it would overpay the balance derived in
``vetora.billing``, and the invoice issuer cannot record payments on
their own invoice (segregation of duties; actor names are attribution,
not authentication - see SECURITY.md).
"""

from __future__ import annotations

from typing import Literal

from vetora.billing import get_invoice
from vetora.common import (
    audit_now,
    insert_or_conflict,
    mutation,
    now_iso,
)
from vetora.errors import InvalidStateError, ValidationError
from vetora.money import format_cents, parse_cents
from vetora.results_finance import Invoice, InvoicePayment
from vetora.store import Store
from vetora.validation import (
    instant_or_now,
    optional_text,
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
    stamp = instant_or_now(paid_at, field="paid at")
    return cents, clean_reference, stamp


# Per movement: allowed statuses, the noun its refusal uses, whose
# hands are segregated from it, and that refusal's wording.
_MONEY_GUARDS: dict[str, tuple[tuple[str, ...], str, Literal["created_by", "issued_by"], str]] = {
    "payment": (
        ("issued", "partially_paid"),
        "payments",
        "issued_by",
        "segregation of duties: the invoice issuer cannot record its payments",
    ),
    "credit": (
        ("issued", "partially_paid", "paid"),
        "credits",
        "created_by",
        "segregation of duties: the invoice creator cannot credit it",
    ),
    "refund": (
        ("issued", "partially_paid", "paid"),
        "refunds",
        "issued_by",
        "segregation of duties: the invoice issuer cannot record its refunds",
    ),
}


def _require_money_invoice(store: Store, invoice_id: int, *, actor: str, movement: str) -> Invoice:
    """The status and segregation guards every money movement shares."""
    statuses, noun, segregated_by, segregation = _MONEY_GUARDS[movement]
    invoice = get_invoice(store, invoice_id)
    if invoice["status"] not in statuses:
        raise InvalidStateError(
            f"invoice {invoice_id} is {invoice['status']}; {noun} need an issued invoice"
        )
    if invoice[segregated_by] == actor:
        raise InvalidStateError(segregation)
    return invoice


def _insert_movement(
    store: Store,
    *,
    actor: str,
    invoice_id: int,
    sql: str,
    params: tuple[object, ...],
    noun: str,
    conflict_noun: str,
    reference: str | None,
    audit_action: str,
    detail: str,
) -> int:
    """Insert one money movement and audit it, in one place.

    Payments, credits and refunds share the insert-or-conflict on
    their reference and the audit entry naming the movement; only
    the table, the wording and the detail differ. ``detail`` carries
    a ``{id}`` placeholder for the new movement's id.
    """
    movement_id = insert_or_conflict(
        store,
        sql,
        params,
        conflict=(
            f"{noun} reference {reference} already exists"
            if reference
            else f"{conflict_noun} conflicts with an existing record"
        ),
    )
    audit_now(store, actor, audit_action, "invoice", invoice_id, detail.format(id=movement_id))
    return movement_id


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
    with mutation(store, actor) as actor:
        require_choice(method, ALL_PAYMENT_METHODS, field="method")
        cents, clean_reference, stamp = _money_input(
            amount, noun="payment", reference=reference, paid_at=paid_at
        )
        invoice = _require_money_invoice(store, invoice_id, actor=actor, movement="payment")
        if cents > invoice["balance_cents"]:
            raise ValidationError(
                f"payment {format_cents(cents)} exceeds the balance {invoice['balance']}"
            )
        payment_id = _insert_movement(
            store,
            actor=actor,
            invoice_id=invoice_id,
            sql="INSERT INTO payments (invoice_id, amount_cents, method, reference,"
            " recorded_by, paid_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            params=(invoice_id, cents, method, clean_reference, actor, stamp, now_iso()),
            noun="payment",
            conflict_noun="payment",
            reference=clean_reference,
            audit_action="payment",
            detail=f"payment {{id}}: {format_cents(cents)}",
        )
    return {**get_invoice(store, invoice_id), "payment_id": payment_id}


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
        invoice = _require_money_invoice(store, invoice_id, actor=actor, movement="credit")
        creditable = invoice["total_cents"] - invoice["credited_cents"]
        if cents > creditable:
            raise ValidationError(
                f"credit {format_cents(cents)} exceeds the creditable"
                f" {format_cents(creditable)}"
            )
        _insert_movement(
            store,
            actor=actor,
            invoice_id=invoice_id,
            sql="INSERT INTO credit_notes (invoice_id, amount_cents, reason, reference,"
            " created_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            params=(invoice_id, cents, clean_reason, clean_reference, actor, now_iso()),
            noun="credit",
            conflict_noun="credit note",
            reference=clean_reference,
            audit_action="credit_note",
            detail=f"credit {{id}}: {format_cents(cents)} {clean_reason}",
        )
    return get_invoice(store, invoice_id)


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
        invoice = _require_money_invoice(store, invoice_id, actor=actor, movement="refund")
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
        _insert_movement(
            store,
            actor=actor,
            invoice_id=invoice_id,
            sql="INSERT INTO refunds (invoice_id, amount_cents, method, reference,"
            " recorded_by, paid_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            params=(invoice_id, cents, method, clean_reference, actor, stamp, now_iso()),
            noun="refund",
            conflict_noun="refund",
            reference=clean_reference,
            audit_action="refund",
            detail=f"refund {{id}}: {format_cents(cents)}",
        )
    return get_invoice(store, invoice_id)
