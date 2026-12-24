"""Invoice drafts built from clinical, boarding and surgery activity.

Every builder refuses rather than silently under-bill: a completed
treatment without a price code stops the visit draft, a boarding stay
and a surgery case can each be invoiced exactly once, and an
administered anaesthesia drug without a price code stops the surgery
draft instead of vanishing from the bill.
"""

from __future__ import annotations

from typing import TypedDict

from pawkeeper.billing import add_invoice_line, create_invoice, invoice_detail
from pawkeeper.boarding import get_stay
from pawkeeper.clinical import get_visit
from pawkeeper.common import (
    audit_now,
)
from pawkeeper.errors import InvalidStateError, ValidationError
from pawkeeper.results_finance import InvoiceDetail
from pawkeeper.store import Store
from pawkeeper.surgery import get_case
from pawkeeper.validation import parse_instant, require_actor


class _Anchor(TypedDict, total=False):
    """The one invoice anchor a draft is built against."""

    visit_id: int
    boarding_stay_id: int
    surgery_case_id: int


class _Line(TypedDict, total=False):
    """One draft line, as ``add_invoice_line`` accepts it."""

    price_code: str | None
    description: str
    quantity: int
    unit_price: str | None


def _draft_invoice(
    store: Store,
    *,
    actor: str,
    anchor: _Anchor,
    discount: str,
    tax_rate_bps: int,
    lines: list[_Line],
    audit_action: str,
    audit_detail: str,
) -> int:
    """Create the anchored invoice, its lines and audit row in the
    caller's transaction; returns the new invoice id."""
    invoice = create_invoice(
        store, actor=actor, discount=discount, tax_rate_bps=tax_rate_bps, **anchor
    )
    invoice_id = invoice["id"]
    for line in lines:
        add_invoice_line(store, actor=actor, invoice_id=invoice_id, **line)
    audit_now(store, actor, audit_action, "invoice", invoice_id, audit_detail)
    return invoice_id


def invoice_from_visit(
    store: Store, *, actor: str, visit_id: int, discount: str = "0", tax_rate_bps: int = 0
) -> InvoiceDetail:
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
        invoice_id = _draft_invoice(
            store,
            actor=actor,
            anchor={"visit_id": visit_id},
            discount=discount,
            tax_rate_bps=tax_rate_bps,
            audit_action="from_visit",
            audit_detail=str(visit["id"]),
            lines=[
                {
                    "price_code": str(row["price_code"]),
                    "description": str(row["description"]),
                    "quantity": int(row["quantity"]),
                }
                for row in treatments
            ],
        )
    return invoice_detail(store, invoice_id)


def invoice_from_boarding(
    store: Store,
    *,
    actor: str,
    stay_id: int,
    price_code: str | None = None,
    unit_price: str | None = None,
    discount: str = "0",
    tax_rate_bps: int = 0,
) -> InvoiceDetail:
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
        start = parse_instant(stay["starts_at"], field="starts at")
        end = parse_instant(stay["ends_at"], field="ends at")
        nights = max(1, (end.date() - start.date()).days)
        # The stay link is written by the INSERT itself: an
        # insert-then-UPDATE pair could leave an unlinked invoice if
        # the second statement failed outside this transaction's guard.
        invoice_id = _draft_invoice(
            store,
            actor=actor,
            anchor={"boarding_stay_id": stay_id},
            discount=discount,
            tax_rate_bps=tax_rate_bps,
            audit_action="from_boarding",
            audit_detail=str(stay_id),
            lines=[
                {
                    "price_code": price_code,
                    "quantity": nights,
                    "unit_price": unit_price,
                    "description": f"Boarding {stay['animal_name']} in"
                    f" {stay['kennel_name']} ({nights} night{'s' if nights != 1 else ''})",
                }
            ],
        )
    return invoice_detail(store, invoice_id)


def invoice_from_surgery(
    store: Store, *, actor: str, case_id: int, discount: str = "0", tax_rate_bps: int = 0
) -> InvoiceDetail:
    """Draft an invoice for a discharged case: procedure plus drugs.

    The procedure line uses the catalogue price link and each
    administered drug its own price code times units dispensed; a
    missing price code on either refuses the whole draft.
    """
    actor = require_actor(actor)
    with store.transaction():
        case = get_case(store, case_id)
        if case["status"] != "discharged":
            raise InvalidStateError(
                f"surgery case {case_id} is {case['status']};"
                " only a discharged case can be invoiced"
            )
        price_code = case["price_code"]
        if not price_code:
            raise InvalidStateError(
                f"procedure {case['procedure_code']} has no price code;"
                " link one before invoicing"
            )
        drugs = store.connection.execute(
            "SELECT m.sku, d.price_code, d.quantity_units, d.administered_dose_mg"
            " FROM anaesthesia_drugs d JOIN medicines m ON m.id = d.medicine_id"
            " WHERE d.case_id = ? AND d.status = 'administered' ORDER BY d.id",
            (case_id,),
        ).fetchall()
        unpriced = [str(row["sku"]) for row in drugs if not row["price_code"]]
        if unpriced:
            raise InvalidStateError(
                "administered drugs without a price code cannot be billed: " + ", ".join(unpriced)
            )
        lines: list[_Line] = [
            {
                "price_code": price_code,
                "description": f"{case['procedure_name']} for {case['animal_name']}",
            }
        ]
        lines.extend(
            {
                "price_code": str(row["price_code"]),
                "description": f"Anaesthesia {row['sku']} {row['administered_dose_mg']} mg",
                "quantity": int(row["quantity_units"]),
            }
            for row in drugs
        )
        invoice_id = _draft_invoice(
            store,
            actor=actor,
            anchor={"surgery_case_id": case_id},
            discount=discount,
            tax_rate_bps=tax_rate_bps,
            audit_action="from_surgery",
            audit_detail=str(case_id),
            lines=lines,
        )
    return invoice_detail(store, invoice_id)
