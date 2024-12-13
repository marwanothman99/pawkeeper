"""Typed result shapes for the billing domain.

Same contract as ``vetora.results``: plain dicts at runtime, declared
``TypedDict`` shapes whose keys mirror the SELECT column lists in
``vetora.prices`` / ``vetora.billing`` one for one, plus the derived
keys the domain presents alongside them - the formatted money twins
(``total`` beside ``total_cents``) and a price item's ``unit_price``.
Nullable columns are ``| None`` and the 0/1 ``active`` column is
``bool``. Status and method fields stay ``str``: schema CHECK
constraints and the domain choice guards enforce their values.

Conversion from a SQLite row happens once, in the ``*_from_row``
converters below, driven by ``vetora.common.fetch_result`` /
``fetch_results``. That Row boundary is the one place a cast is
allowed, because the SELECT list is the contract the shape
describes; the converters also present 0/1 columns as booleans and
derive the formatted twins, so no billing module carries its own
row-dict, bool or money fix-up copy.
"""

from __future__ import annotations

import sqlite3
from typing import TypedDict, cast

from vetora.common import bool_fields
from vetora.money import add_formatted_cents, format_cents


class PriceItem(TypedDict):
    id: int
    code: str
    name: str
    unit_cents: int
    unit_price: str
    active: bool
    created_at: str


class Invoice(TypedDict):
    id: int
    owner_id: int
    owner_name: str
    visit_id: int | None
    appointment_id: int | None
    boarding_stay_id: int | None
    surgery_case_id: int | None
    status: str
    discount_cents: int
    tax_rate_bps: int
    subtotal_cents: int
    subtotal: str
    tax_cents: int
    tax: str
    total_cents: int
    total: str
    paid_cents: int
    paid: str
    credited_cents: int
    credited: str
    refunded_cents: int
    refunded: str
    balance_cents: int
    balance: str
    created_by: str
    issued_by: str | None
    issued_at: str | None
    void_reason: str | None
    created_at: str


class InvoicePayment(Invoice):
    """An invoice after a payment, naming the payment just recorded."""

    payment_id: int


class InvoiceLine(TypedDict):
    id: int
    invoice_id: int
    price_code: str | None
    description: str
    quantity: int
    unit_cents: int
    line_total_cents: int
    created_at: str


class _RecordedMoney(TypedDict):
    """The money movement payments and refunds share, key for key."""

    id: int
    invoice_id: int
    amount_cents: int
    method: str
    reference: str | None
    recorded_by: str
    paid_at: str
    created_at: str


class Payment(_RecordedMoney):
    pass


class Refund(_RecordedMoney):
    pass


class CreditNote(TypedDict):
    id: int
    invoice_id: int
    amount_cents: int
    reason: str
    reference: str | None
    created_by: str
    created_at: str


class InvoiceDetail(TypedDict):
    invoice: Invoice
    lines: list[InvoiceLine]
    payments: list[Payment]
    credit_notes: list[CreditNote]
    refunds: list[Refund]


def price_item_from_row(row: sqlite3.Row) -> PriceItem:
    item = bool_fields(row, "active")
    item["unit_price"] = format_cents(int(item["unit_cents"]))
    return cast(PriceItem, item)


def invoice_from_row(row: sqlite3.Row) -> Invoice:
    return cast(
        Invoice,
        add_formatted_cents(
            dict(row),
            "subtotal_cents",
            "tax_cents",
            "total_cents",
            "paid_cents",
            "credited_cents",
            "refunded_cents",
            "balance_cents",
        ),
    )


def invoice_line_from_row(row: sqlite3.Row) -> InvoiceLine:
    return cast(InvoiceLine, dict(row))


def payment_from_row(row: sqlite3.Row) -> Payment:
    return cast(Payment, dict(row))


def credit_note_from_row(row: sqlite3.Row) -> CreditNote:
    return cast(CreditNote, dict(row))


def refund_from_row(row: sqlite3.Row) -> Refund:
    return cast(Refund, dict(row))
