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
from vetora.cli_dispatch import Spec, dispatch_spec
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


# Dispatch table, as in cli_registry: (command, action) -> domain
# function, the argparse dests it takes, and whether it is a mutation
# needing the audited actor. Pay and refund are separate rows even
# though their arguments match; only the ledger differs.
_SPECS: dict[tuple[str, str], Spec] = {
    ("price", "add"): (create_price_item, ("code", "name", "unit_price"), True),
    ("price", "list"): (list_price_items, ("active_only",), False),
    ("price", "deactivate"): (deactivate_price_item, ("code",), True),
    ("invoice", "create"): (
        create_invoice,
        ("owner_id", "visit_id", "appointment_id", "discount", "tax_rate_bps"),
        True,
    ),
    ("invoice", "from-visit"): (
        invoice_from_visit,
        ("visit_id", "discount", "tax_rate_bps"),
        True,
    ),
    ("invoice", "add-line"): (
        add_invoice_line,
        ("invoice_id", "description", "price_code", "quantity", "unit_price"),
        True,
    ),
    ("invoice", "list"): (list_invoices, ("owner_id", "status", "limit"), False),
    ("invoice", "show"): (invoice_detail, ("invoice_id",), False),
    ("invoice", "issue"): (issue_invoice, ("invoice_id",), True),
    ("invoice", "void"): (void_invoice, ("invoice_id", "reason"), True),
    ("invoice", "from-boarding"): (
        invoice_from_boarding,
        ("stay_id", "price_code", "unit_price", "discount", "tax_rate_bps"),
        True,
    ),
    ("invoice", "from-surgery"): (
        invoice_from_surgery,
        ("case_id", "discount", "tax_rate_bps"),
        True,
    ),
    ("invoice", "credit"): (
        issue_credit_note,
        ("invoice_id", "amount", "reason", "reference"),
        True,
    ),
    ("invoice", "pay"): (
        record_payment,
        ("invoice_id", "amount", "method", "reference", "paid_at"),
        True,
    ),
    ("invoice", "refund"): (
        record_refund,
        ("invoice_id", "amount", "method", "reference", "paid_at"),
        True,
    ),
}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    spec = _SPECS.get((args.command, args.action))
    if spec is None:
        return None
    return dispatch_spec(store, args, spec)
