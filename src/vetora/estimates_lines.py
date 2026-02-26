"""Estimate lines and draft terms: editable only before sending.

A line prices exactly as an invoice line does - a price-list code
snapshots the list price, or a named description and unit price -
and may instead reference a catalogued medicine, whose name becomes
the default description while the unit price is still named
explicitly, because the medicine catalogue carries no price. Once
an estimate is sent its lines and terms are what the client is
looking at, so every edit here refuses a non-draft; changing a sent
estimate means revising it (``vetora.estimates_lifecycle``).
"""

from __future__ import annotations

from vetora.common import audit_now, fetch_results, insert_audited, now_iso
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.estimates import _terms, get_estimate
from vetora.inventory import get_medicine
from vetora.prices import resolve_charge_line
from vetora.results_estimates import (
    Estimate,
    EstimateConsent,
    EstimateDetail,
    EstimateLine,
    estimate_consent_from_row,
    estimate_line_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_date,
    require_actor,
    require_bounded_int,
    require_positive_id,
    require_text,
    utc_today,
)

_LINE_SELECT = (
    "SELECT l.id, l.estimate_id, l.price_code, l.medicine_id,"
    " m.sku AS medicine_sku, m.name AS medicine_name, l.description,"
    " l.quantity, l.unit_cents, l.quantity * l.unit_cents"
    " AS line_total_cents, l.created_at FROM estimate_lines l"
    " LEFT JOIN medicines m ON m.id = l.medicine_id"
)


def estimate_lines(store: Store, estimate_id: int) -> list[EstimateLine]:
    return fetch_results(
        store,
        _LINE_SELECT + " WHERE l.estimate_id = ? ORDER BY l.id",
        (estimate_id,),
        convert=estimate_line_from_row,
    )


def estimate_consent(store: Store, estimate_id: int) -> EstimateConsent | None:
    rows = fetch_results(
        store,
        "SELECT id, estimate_id, accepted_by, channel, recorded_by,"
        " recorded_at, consent_text_version, consent_text, consent_hash,"
        " notes FROM estimate_consents WHERE estimate_id = ?",
        (estimate_id,),
        convert=estimate_consent_from_row,
    )
    return rows[0] if rows else None


def estimate_detail(store: Store, estimate_id: int) -> EstimateDetail:
    return {
        "estimate": get_estimate(store, estimate_id),
        "lines": estimate_lines(store, estimate_id),
        "consent": estimate_consent(store, estimate_id),
    }


def require_draft(store: Store, estimate_id: int) -> Estimate:
    estimate = get_estimate(store, estimate_id)
    if estimate["status"] != "draft":
        raise InvalidStateError(
            f"estimate {estimate_id} is {estimate['effective_status']};"
            " only drafts can change - revise it instead"
        )
    return estimate


def add_estimate_line(
    store: Store,
    *,
    actor: str,
    estimate_id: int,
    description: str | None = None,
    price_code: str | None = None,
    medicine_sku: str | None = None,
    quantity: int = 1,
    unit_price: str | None = None,
) -> EstimateLine:
    actor = require_actor(actor)
    count = require_bounded_int(quantity, field="quantity", minimum=1, maximum=100000)
    if price_code is not None and medicine_sku is not None:
        raise ValidationError("give a price code or a medicine sku, not both")
    with store.transaction():
        require_draft(store, estimate_id)
        medicine_id = None
        if medicine_sku is not None:
            medicine = get_medicine(store, medicine_sku)
            medicine_id = medicine["id"]
            description = description or medicine["name"]
        clean_code, clean_description, cents = resolve_charge_line(
            store, description=description, price_code=price_code, unit_price=unit_price
        )
        line_id = insert_audited(
            store,
            "INSERT INTO estimate_lines (estimate_id, price_code, medicine_id,"
            " description, quantity, unit_cents, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                estimate_id,
                clean_code,
                medicine_id,
                clean_description,
                count,
                cents,
                now_iso(),
            ),
            actor=actor,
            action="add_line",
            entity="estimate",
            detail=clean_description,
        )
    return next(line for line in estimate_lines(store, estimate_id) if line["id"] == line_id)


def remove_estimate_line(
    store: Store, *, actor: str, estimate_id: int, line_id: int
) -> EstimateDetail:
    actor = require_actor(actor)
    require_positive_id(line_id, field="line id")
    with store.transaction():
        require_draft(store, estimate_id)
        cursor = store.connection.execute(
            "DELETE FROM estimate_lines WHERE id = ? AND estimate_id = ?",
            (line_id, estimate_id),
        )
        if cursor.rowcount == 0:
            raise NotFoundError(f"estimate {estimate_id} has no line {line_id}")
        audit_now(store, actor, "remove_line", "estimate", estimate_id, f"line {line_id}")
    return estimate_detail(store, estimate_id)


def update_estimate(
    store: Store,
    *,
    actor: str,
    estimate_id: int,
    title: str | None = None,
    valid_until: str | None = None,
    discount: str | None = None,
    tax_rate_bps: int | None = None,
    deposit: str | None = None,
    deposit_percent_bps: int | None = None,
    clear_deposit: bool = False,
    notes: str | None = None,
) -> Estimate:
    """Amend a draft's terms; sent estimates are revised, not edited."""
    actor = require_actor(actor)
    if deposit is not None and deposit_percent_bps is not None:
        raise ValidationError("give a deposit amount or a deposit percentage, not both")
    if clear_deposit and (deposit is not None or deposit_percent_bps is not None):
        raise ValidationError("clear the deposit or set one, not both")
    with store.transaction():
        current = require_draft(store, estimate_id)
        clean_title = (
            require_text(title, field="title", max_length=200)
            if title is not None
            else current["title"]
        )
        valid = current["valid_until"]
        if valid_until is not None:
            parsed = parse_date(valid_until, field="valid until")
            if parsed < utc_today():
                raise ValidationError("valid until must not be in the past")
            valid = parsed.isoformat()
        discount_cents, tax, deposit_cents, percent = _terms(
            discount=discount if discount is not None else current["discount"],
            tax_rate_bps=tax_rate_bps if tax_rate_bps is not None else current["tax_rate_bps"],
            deposit=deposit,
            deposit_percent_bps=deposit_percent_bps,
        )
        if deposit is None and deposit_percent_bps is None and not clear_deposit:
            deposit_cents, percent = current["deposit_cents"], current["deposit_percent_bps"]
        clean_notes = (
            optional_text(notes, field="notes", max_length=1000)
            if notes is not None
            else current["notes"]
        )
        store.connection.execute(
            "UPDATE estimates SET title = ?, valid_until = ?, discount_cents = ?,"
            " tax_rate_bps = ?, deposit_cents = ?, deposit_percent_bps = ?,"
            " notes = ? WHERE id = ?",
            (
                clean_title,
                valid,
                discount_cents,
                tax,
                deposit_cents,
                percent,
                clean_notes,
                estimate_id,
            ),
        )
        audit_now(store, actor, "update", "estimate", estimate_id, clean_title)
    return get_estimate(store, estimate_id)
