"""CLI surface for billing; parsing and formatting only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.billing import (
    INVOICE_STATUSES,
    add_invoice_line,
    create_invoice,
    invoice_detail,
    issue_invoice,
    list_invoices,
    void_invoice,
)
from vetora.invoice_drafts import invoice_from_boarding, invoice_from_surgery, invoice_from_visit
from vetora.payments import PAYMENT_METHODS, issue_credit_note, record_payment, record_refund
from vetora.prices import create_price_item, deactivate_price_item, list_price_items
from vetora.store import Store


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    price = commands.add_parser("price", help="price list").add_subparsers(
        dest="action", required=True
    )
    add = price.add_parser("add", help="add a price item")
    add.add_argument("--code", required=True)
    add.add_argument("--name", required=True)
    add.add_argument("--unit-price", required=True, help="decimal, e.g. 45.00")
    listing = price.add_parser("list", help="list price items")
    listing.add_argument("--active-only", action="store_true")
    deactivate = price.add_parser("deactivate", help="deactivate a price item")
    deactivate.add_argument("code")

    invoice = commands.add_parser("invoice", help="invoices and payments").add_subparsers(
        dest="action", required=True
    )
    create = invoice.add_parser("create", help="draft an invoice")
    create.add_argument("--owner-id", type=int)
    create.add_argument("--visit-id", type=int)
    create.add_argument("--appointment-id", type=int)
    create.add_argument("--discount", default="0")
    create.add_argument("--tax-rate-bps", type=int, default=0)
    from_visit = invoice.add_parser("from-visit", help="draft an invoice from completed treatments")
    from_visit.add_argument("--visit-id", type=int, required=True)
    from_visit.add_argument("--discount", default="0")
    from_visit.add_argument("--tax-rate-bps", type=int, default=0)
    line = invoice.add_parser("add-line", help="add a line to a draft invoice")
    line.add_argument("invoice_id", type=int)
    line.add_argument("--price-code")
    line.add_argument("--description")
    line.add_argument("--quantity", type=int, default=1)
    line.add_argument("--unit-price")
    listing = invoice.add_parser("list", help="list invoices with balances")
    listing.add_argument("--owner-id", type=int)
    listing.add_argument("--status", choices=INVOICE_STATUSES)
    listing.add_argument("--limit", type=int, default=100)
    show = invoice.add_parser("show", help="show an invoice with lines and payments")
    show.add_argument("invoice_id", type=int)
    issue = invoice.add_parser("issue", help="issue a draft invoice (not its creator)")
    issue.add_argument("invoice_id", type=int)
    void = invoice.add_parser("void", help="void an unpaid invoice")
    void.add_argument("invoice_id", type=int)
    void.add_argument("--reason", required=True)
    pay = invoice.add_parser("pay", help="record a payment (not the issuer)")
    pay.add_argument("invoice_id", type=int)
    pay.add_argument("--amount", required=True)
    pay.add_argument("--method", choices=PAYMENT_METHODS, required=True)
    pay.add_argument("--reference")
    pay.add_argument("--paid-at", help="ISO-8601 with timezone")
    from_boarding = invoice.add_parser("from-boarding", help="draft an invoice for a stay")
    from_boarding.add_argument("--stay-id", type=int, required=True)
    from_boarding.add_argument("--price-code")
    from_boarding.add_argument("--unit-price", help="nightly price, decimal")
    from_boarding.add_argument("--discount", default="0")
    from_boarding.add_argument("--tax-rate-bps", type=int, default=0)
    from_surgery = invoice.add_parser(
        "from-surgery", help="draft an invoice for a discharged surgery case"
    )
    from_surgery.add_argument("--case-id", type=int, required=True)
    from_surgery.add_argument("--discount", default="0")
    from_surgery.add_argument("--tax-rate-bps", type=int, default=0)
    credit = invoice.add_parser("credit", help="issue a credit note (not the creator)")
    credit.add_argument("invoice_id", type=int)
    credit.add_argument("--amount", required=True)
    credit.add_argument("--reason", required=True)
    credit.add_argument("--reference")
    refund = invoice.add_parser("refund", help="refund a creditable excess (not the issuer)")
    refund.add_argument("invoice_id", type=int)
    refund.add_argument("--amount", required=True)
    refund.add_argument("--method", choices=PAYMENT_METHODS, required=True)
    refund.add_argument("--reference")
    refund.add_argument("--paid-at", help="ISO-8601 with timezone")


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    if args.command == "price" and args.action == "add":
        return create_price_item(
            store, actor=args.actor, code=args.code, name=args.name, unit_price=args.unit_price
        )
    if args.command == "price" and args.action == "list":
        return list_price_items(store, active_only=args.active_only)
    if args.command == "price":
        return deactivate_price_item(store, actor=args.actor, code=args.code)
    if args.command == "invoice" and args.action == "create":
        return create_invoice(
            store,
            actor=args.actor,
            owner_id=args.owner_id,
            visit_id=args.visit_id,
            appointment_id=args.appointment_id,
            discount=args.discount,
            tax_rate_bps=args.tax_rate_bps,
        )
    if args.command == "invoice" and args.action == "from-visit":
        return invoice_from_visit(
            store,
            actor=args.actor,
            visit_id=args.visit_id,
            discount=args.discount,
            tax_rate_bps=args.tax_rate_bps,
        )
    if args.command == "invoice" and args.action == "add-line":
        return add_invoice_line(
            store,
            actor=args.actor,
            invoice_id=args.invoice_id,
            description=args.description,
            price_code=args.price_code,
            quantity=args.quantity,
            unit_price=args.unit_price,
        )
    if args.command == "invoice" and args.action == "list":
        return list_invoices(store, owner_id=args.owner_id, status=args.status, limit=args.limit)
    if args.command == "invoice" and args.action == "show":
        return invoice_detail(store, args.invoice_id)
    if args.command == "invoice" and args.action == "issue":
        return issue_invoice(store, actor=args.actor, invoice_id=args.invoice_id)
    if args.command == "invoice" and args.action == "void":
        return void_invoice(store, actor=args.actor, invoice_id=args.invoice_id, reason=args.reason)
    if args.command == "invoice" and args.action == "from-boarding":
        return invoice_from_boarding(
            store,
            actor=args.actor,
            stay_id=args.stay_id,
            price_code=args.price_code,
            unit_price=args.unit_price,
            discount=args.discount,
            tax_rate_bps=args.tax_rate_bps,
        )
    if args.command == "invoice" and args.action == "from-surgery":
        return invoice_from_surgery(
            store,
            actor=args.actor,
            case_id=args.case_id,
            discount=args.discount,
            tax_rate_bps=args.tax_rate_bps,
        )
    if args.command == "invoice" and args.action == "credit":
        return issue_credit_note(
            store,
            actor=args.actor,
            invoice_id=args.invoice_id,
            amount=args.amount,
            reason=args.reason,
            reference=args.reference,
        )
    if args.command == "invoice":
        # Pay and refund take identical arguments; only the ledger differs.
        record = record_refund if args.action == "refund" else record_payment
        return record(
            store,
            actor=args.actor,
            invoice_id=args.invoice_id,
            amount=args.amount,
            method=args.method,
            reference=args.reference,
            paid_at=args.paid_at,
        )
    return None
