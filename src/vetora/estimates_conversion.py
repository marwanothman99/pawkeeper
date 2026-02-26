"""Converting an accepted estimate to its invoice, and deposit money.

Conversion creates the draft invoice through the billing creation
path - same owner derivation, discount, tax rate and line pricing -
inside the same transaction, copying every line at its estimated
unit price, so an accepted estimate and its invoice can never
half-exist and the invoice total starts exactly where the estimate
left it. Deposit money is recorded against the estimate itself,
capped at the deposit due the totals view derives, because a
deposit is taken before any invoice exists to pay against; it does
not move onto the invoice at conversion, and the variance report
names it beside the invoice actuals.
"""

from __future__ import annotations

from vetora.billing import add_invoice_line, create_invoice
from vetora.common import audit_now
from vetora.errors import InvalidStateError, ValidationError
from vetora.estimates import get_estimate
from vetora.estimates_lines import estimate_lines
from vetora.money import format_cents, parse_cents
from vetora.payments import PAYMENT_METHODS
from vetora.results_estimates import Estimate, EstimateConversion
from vetora.store import Store
from vetora.validation import (
    optional_text,
    past_instant_or_now,
    require_actor,
    require_choice,
)


def convert_estimate(
    store: Store, *, actor: str, estimate_id: int, converted_at: str | None = None
) -> EstimateConversion:
    """Turn an accepted estimate into its draft invoice, lines copied."""
    actor = require_actor(actor)
    stamp = past_instant_or_now(converted_at, field="converted at")
    with store.transaction():
        estimate = get_estimate(store, estimate_id)
        if estimate["status"] != "accepted":
            raise InvalidStateError(
                f"estimate {estimate_id} is {estimate['effective_status']};"
                " only an accepted estimate converts to an invoice"
            )
        if estimate["converted_invoice_id"] is not None:
            raise InvalidStateError(
                f"estimate {estimate_id} already converted to invoice"
                f" {estimate['converted_invoice_id']}"
            )
        invoice = create_invoice(
            store,
            actor=actor,
            owner_id=estimate["owner_id"],
            discount=estimate["discount"],
            tax_rate_bps=estimate["tax_rate_bps"],
        )
        for line in estimate_lines(store, estimate_id):
            add_invoice_line(
                store,
                actor=actor,
                invoice_id=invoice["id"],
                description=line["description"],
                quantity=line["quantity"],
                unit_price=format_cents(line["unit_cents"]),
            )
        store.connection.execute(
            "UPDATE estimates SET converted_invoice_id = ?, converted_at = ?" " WHERE id = ?",
            (invoice["id"], stamp, estimate_id),
        )
        audit_now(
            store,
            actor,
            "convert",
            "estimate",
            estimate_id,
            f"invoice {invoice['id']} total {estimate['total']}",
        )
    return {"estimate": get_estimate(store, estimate_id), "invoice_id": invoice["id"]}


def record_estimate_deposit(
    store: Store,
    *,
    actor: str,
    estimate_id: int,
    amount: str,
    method: str,
    reference: str | None = None,
    paid_at: str | None = None,
) -> Estimate:
    actor = require_actor(actor)
    require_choice(method, PAYMENT_METHODS, field="method")
    cents = parse_cents(amount, field="amount")
    if cents <= 0:
        raise ValidationError("deposit amount must be positive")
    clean_reference = optional_text(reference, field="reference", max_length=120)
    stamp = past_instant_or_now(paid_at, field="paid at")
    with store.transaction():
        estimate = get_estimate(store, estimate_id)
        if estimate["status"] not in ("sent", "accepted"):
            raise InvalidStateError(
                f"estimate {estimate_id} is {estimate['effective_status']};"
                " deposits are taken on sent or accepted estimates"
            )
        if estimate["deposit_due_cents"] == 0:
            raise InvalidStateError(f"estimate {estimate_id} requires no deposit")
        if cents > estimate["deposit_balance_cents"]:
            raise ValidationError(
                f"deposit {format_cents(cents)} exceeds the deposit balance"
                f" {estimate['deposit_balance']}"
            )
        store.connection.execute(
            "UPDATE estimates SET deposit_paid_cents = deposit_paid_cents + ?,"
            " deposit_method = ?, deposit_reference = ?, deposit_paid_at = ?"
            " WHERE id = ?",
            (cents, method, clean_reference, stamp, estimate_id),
        )
        audit_now(
            store,
            actor,
            "deposit",
            "estimate",
            estimate_id,
            f"{format_cents(cents)} via {method}",
        )
    return get_estimate(store, estimate_id)
