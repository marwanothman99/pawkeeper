"""Billing: price list, invoices and payments in integer USD cents.

Totals are always derived in SQL from lines and payments, never stored,
so they cannot drift from the underlying rows. Segregation of duties is
enforced on actor names: the person who created an invoice cannot issue
it, and the person who issued it cannot record its payments. Actor names
are attribution, not authentication (see SECURITY.md), but the rule still
catches the common one-person-does-everything mistake.
"""

from __future__ import annotations

from typing import Any

from vetora.clinical import get_visit
from vetora.common import insert_or_conflict, now_iso, row_dict
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.money import format_cents, parse_cents, require_non_negative
from vetora.prices import get_price_item
from vetora.registry import get_owner
from vetora.scheduling import get_appointment
from vetora.store import Store
from vetora.validation import (
    format_instant,
    optional_text,
    parse_instant,
    require_actor,
    require_positive_id,
    require_text,
)

PAYMENT_METHODS = ("cash", "card", "transfer", "other")
INVOICE_STATUSES = ("draft", "issued", "partially_paid", "paid", "void")

_INVOICE_SELECT = (
    "WITH totals AS ("
    " SELECT i.id,"
    "  COALESCE((SELECT SUM(quantity * unit_cents) FROM invoice_lines"
    "            WHERE invoice_id = i.id), 0) AS subtotal_cents,"
    "  COALESCE((SELECT SUM(amount_cents) FROM payments"
    "            WHERE invoice_id = i.id), 0) AS paid_cents"
    " FROM invoices i)"
    " SELECT i.id, i.owner_id, o.full_name AS owner_name, i.visit_id,"
    " i.appointment_id, i.status, i.discount_cents, i.tax_rate_bps,"
    " t.subtotal_cents,"
    " CAST(((t.subtotal_cents - i.discount_cents) * i.tax_rate_bps + 5000) / 10000"
    "      AS INTEGER) AS tax_cents,"
    " t.subtotal_cents - i.discount_cents"
    "   + CAST(((t.subtotal_cents - i.discount_cents) * i.tax_rate_bps + 5000) / 10000"
    "          AS INTEGER) AS total_cents,"
    " t.paid_cents,"
    " t.subtotal_cents - i.discount_cents"
    "   + CAST(((t.subtotal_cents - i.discount_cents) * i.tax_rate_bps + 5000) / 10000"
    "          AS INTEGER) - t.paid_cents AS balance_cents,"
    " i.created_by, i.issued_by, i.issued_at, i.void_reason, i.created_at"
    " FROM invoices i JOIN owners o ON o.id = i.owner_id"
    " JOIN totals t ON t.id = i.id"
)


def _money_fields(row: dict[str, Any]) -> dict[str, Any]:
    for key in ("subtotal_cents", "tax_cents", "total_cents", "paid_cents", "balance_cents"):
        row[key.replace("_cents", "")] = format_cents(int(row[key]))
    return row


def create_invoice(
    store: Store,
    *,
    actor: str,
    owner_id: int | None = None,
    visit_id: int | None = None,
    appointment_id: int | None = None,
    discount: str = "0",
    tax_rate_bps: int = 0,
) -> dict[str, Any]:
    actor = require_actor(actor)
    given = [value is not None for value in (owner_id, visit_id, appointment_id)]
    if sum(given) != 1:
        raise ValidationError("give exactly one of owner id, visit id or appointment id")
    discount_cents = require_non_negative(parse_cents(discount, field="discount"), field="discount")
    if not 0 <= tax_rate_bps <= 10000:
        raise ValidationError("tax rate must be between 0 and 10000 basis points")
    with store.transaction():
        if visit_id is not None:
            resolved_owner = int(get_visit(store, visit_id)["owner_id"])
        elif appointment_id is not None:
            appointment = get_appointment(store, appointment_id)
            row = store.connection.execute(
                "SELECT owner_id FROM animals WHERE id = ?", (appointment["animal_id"],)
            ).fetchone()
            resolved_owner = int(row[0])
        elif owner_id is not None:
            resolved_owner = owner_id
        else:  # pragma: no cover - the exactly-one check above refuses this
            raise ValidationError("give exactly one of owner id, visit id or appointment id")
        get_owner(store, resolved_owner)
        cursor = store.connection.execute(
            "INSERT INTO invoices (owner_id, visit_id, appointment_id, discount_cents,"
            " tax_rate_bps, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                resolved_owner,
                visit_id,
                appointment_id,
                discount_cents,
                tax_rate_bps,
                actor,
                now_iso(),
            ),
        )
        invoice_id = int(cursor.lastrowid or 0)
        store.audit(actor, "create", "invoice", invoice_id, "", now_iso())
    return get_invoice(store, invoice_id)


def get_invoice(store: Store, invoice_id: int) -> dict[str, Any]:
    require_positive_id(invoice_id, field="invoice id")
    row = store.connection.execute(_INVOICE_SELECT + " WHERE i.id = ?", (invoice_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"invoice {invoice_id} does not exist")
    return _money_fields(row_dict(row))


def list_invoices(
    store: Store, *, owner_id: int | None = None, status: str | None = None, limit: int = 100
) -> list[dict[str, Any]]:
    if status is not None and status not in INVOICE_STATUSES:
        raise ValidationError(
            f"status must be one of {', '.join(INVOICE_STATUSES)}, got {status!r}"
        )
    if limit <= 0:
        raise ValidationError("limit must be positive")
    rows = store.connection.execute(
        _INVOICE_SELECT + " WHERE (? IS NULL OR i.owner_id = ?)"
        " AND (? IS NULL OR i.status = ?) ORDER BY i.id DESC LIMIT ?",
        (owner_id, owner_id, status, status, limit),
    ).fetchall()
    return [_money_fields(row_dict(row)) for row in rows]


def invoice_detail(store: Store, invoice_id: int) -> dict[str, Any]:
    invoice = get_invoice(store, invoice_id)
    lines = store.connection.execute(
        "SELECT id, invoice_id, price_code, description, quantity, unit_cents,"
        " quantity * unit_cents AS line_total_cents, created_at"
        " FROM invoice_lines WHERE invoice_id = ? ORDER BY id",
        (invoice_id,),
    ).fetchall()
    payments = store.connection.execute(
        "SELECT id, invoice_id, amount_cents, method, reference, recorded_by, paid_at,"
        " created_at FROM payments WHERE invoice_id = ? ORDER BY paid_at, id",
        (invoice_id,),
    ).fetchall()
    return {
        "invoice": invoice,
        "lines": [row_dict(row) for row in lines],
        "payments": [row_dict(row) for row in payments],
    }


def _require_draft(store: Store, invoice_id: int) -> dict[str, Any]:
    invoice = get_invoice(store, invoice_id)
    if invoice["status"] != "draft":
        raise InvalidStateError(
            f"invoice {invoice_id} is {invoice['status']}; only drafts can change"
        )
    return invoice


def add_invoice_line(
    store: Store,
    *,
    actor: str,
    invoice_id: int,
    description: str | None = None,
    price_code: str | None = None,
    quantity: int = 1,
    unit_price: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    if quantity <= 0:
        raise ValidationError("quantity must be positive")
    with store.transaction():
        _require_draft(store, invoice_id)
        clean_code = None
        if price_code is not None:
            item = get_price_item(store, price_code)
            if not item["active"]:
                raise InvalidStateError(f"price code {item['code']} is inactive")
            clean_code = str(item["code"])
            cents = int(item["unit_cents"])
            clean_description = require_text(
                description or str(item["name"]), field="description", max_length=500
            )
            if unit_price is not None:
                raise ValidationError("give a price code or a unit price, not both")
        else:
            if description is None or unit_price is None:
                raise ValidationError("a line needs a price code, or description and unit price")
            clean_description = require_text(description, field="description", max_length=500)
            cents = require_non_negative(
                parse_cents(unit_price, field="unit price"), field="unit price"
            )
        cursor = store.connection.execute(
            "INSERT INTO invoice_lines (invoice_id, price_code, description, quantity,"
            " unit_cents, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (invoice_id, clean_code, clean_description, quantity, cents, now_iso()),
        )
        line_id = int(cursor.lastrowid or 0)
        store.audit(actor, "add_line", "invoice", invoice_id, clean_description, now_iso())
    detail = invoice_detail(store, invoice_id)
    return next(line for line in detail["lines"] if line["id"] == line_id)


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


def issue_invoice(store: Store, *, actor: str, invoice_id: int) -> dict[str, Any]:
    actor = require_actor(actor)
    with store.transaction():
        invoice = _require_draft(store, invoice_id)
        if invoice["created_by"] == actor:
            raise InvalidStateError("segregation of duties: the invoice creator cannot issue it")
        if int(invoice["subtotal_cents"]) <= 0:
            raise InvalidStateError(f"invoice {invoice_id} has no chargeable lines")
        if int(invoice["discount_cents"]) > int(invoice["subtotal_cents"]):
            raise ValidationError("discount must not exceed the subtotal")
        store.connection.execute(
            "UPDATE invoices SET status = 'issued', issued_by = ?, issued_at = ? WHERE id = ?",
            (actor, now_iso(), invoice_id),
        )
        store.audit(actor, "issue", "invoice", invoice_id, str(invoice["total"]), now_iso())
    return get_invoice(store, invoice_id)


def void_invoice(store: Store, *, actor: str, invoice_id: int, reason: str) -> dict[str, Any]:
    actor = require_actor(actor)
    clean_reason = require_text(reason, field="void reason", max_length=500)
    with store.transaction():
        invoice = get_invoice(store, invoice_id)
        if invoice["status"] in ("paid", "void"):
            raise InvalidStateError(f"invoice {invoice_id} is {invoice['status']} and final")
        if int(invoice["paid_cents"]) > 0:
            raise InvalidStateError("an invoice with payments cannot be voided")
        store.connection.execute(
            "UPDATE invoices SET status = 'void', void_reason = ? WHERE id = ?",
            (clean_reason, invoice_id),
        )
        store.audit(actor, "void", "invoice", invoice_id, clean_reason, now_iso())
    return get_invoice(store, invoice_id)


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
            conflict=f"payment reference {clean_reference} already exists",
        )
        updated = get_invoice(store, invoice_id)
        new_status = "paid" if int(updated["balance_cents"]) == 0 else "partially_paid"
        store.connection.execute(
            "UPDATE invoices SET status = ? WHERE id = ?", (new_status, invoice_id)
        )
        store.audit(actor, "payment", "invoice", invoice_id, format_cents(cents), now_iso())
        _ = payment_id
    return get_invoice(store, invoice_id)
