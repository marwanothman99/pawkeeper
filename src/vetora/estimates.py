"""Treatment estimates: priced proposals a client consents to.

An estimate names the animal (the client is derived from it), the
branch proposing the treatment, a title and a validity date, with
the discount and tax rate in the same integer cents and basis points
an invoice carries - so an accepted estimate converts to an invoice
without re-pricing. Lines price exactly as invoice lines do (a
price-list code snapshots the list price, or a named description and
unit price), and may instead reference a catalogued medicine, whose
name becomes the default description while the unit price is still
named explicitly, because the medicine catalogue carries no price.
Totals and the deposit due are derived in SQL by the
``estimate_totals`` view, never stored.

Lines and terms are editable only while the estimate is a draft:
once sent, the client is looking at those numbers, so changing them
means revising (``vetora.estimates_lifecycle``), which supersedes
the sent estimate with a new draft. A deceased animal cannot be
given a new estimate.
"""

from __future__ import annotations

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import fetch_filtered, insert_audited, now_iso, result_getter
from vetora.errors import ValidationError
from vetora.money import parse_cents, require_non_negative
from vetora.registry import get_animal, require_living_animal
from vetora.results_estimates import Estimate, estimate_from_row
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_date,
    require_actor,
    require_bounded_int,
    require_choice,
    require_positive_id,
    require_text,
    utc_today,
)

ESTIMATE_STATUSES = ("draft", "sent", "accepted", "declined", "superseded")
EFFECTIVE_STATUSES = (*ESTIMATE_STATUSES, "expired")
CONSENT_CHANNELS = ("in_person", "phone", "email", "portal")
CONSENT_TEXT_VERSION = "estimate-consent-v1"

# The derived totals live in the estimate_totals view; this SELECT
# only names the animal, its owner and the branch beside them, so
# get, list and every report read the same numbers.
ESTIMATE_SELECT = (
    "SELECT t.id, t.animal_id, a.name AS animal_name, a.species,"
    " a.owner_id, o.full_name AS owner_name,"
    " t.branch_id, br.code AS branch_code, t.title, t.status,"
    " t.effective_status, t.valid_until, t.discount_cents,"
    " t.tax_rate_bps, t.subtotal_cents, t.tax_cents, t.total_cents,"
    " t.line_count, t.deposit_cents, t.deposit_percent_bps,"
    " t.deposit_due_cents, t.deposit_paid_cents,"
    " t.deposit_balance_cents, t.deposit_status, t.deposit_method,"
    " t.deposit_reference, t.deposit_paid_at, t.sent_at, t.decided_at,"
    " t.decline_reason, t.superseded_by_id, t.converted_invoice_id,"
    " t.converted_at, t.notes, t.created_by, t.created_at"
    " FROM estimate_totals t"
    " JOIN animals a ON a.id = t.animal_id"
    " JOIN owners o ON o.id = a.owner_id"
    " JOIN branches br ON br.id = t.branch_id"
)

get_estimate = result_getter(ESTIMATE_SELECT, "t", "estimate", estimate_from_row)


def _terms(
    *, discount: str, tax_rate_bps: int, deposit: str | None, deposit_percent_bps: int | None
) -> tuple[int, int, int | None, int | None]:
    """The money terms an estimate and its revision share, validated."""
    discount_cents = require_non_negative(parse_cents(discount, field="discount"), field="discount")
    tax = require_bounded_int(tax_rate_bps, field="tax rate basis points", minimum=0, maximum=10000)
    if deposit is not None and deposit_percent_bps is not None:
        raise ValidationError("give a deposit amount or a deposit percentage, not both")
    deposit_cents = (
        require_non_negative(parse_cents(deposit, field="deposit"), field="deposit")
        if deposit is not None
        else None
    )
    percent = (
        require_bounded_int(
            deposit_percent_bps, field="deposit percent basis points", minimum=0, maximum=10000
        )
        if deposit_percent_bps is not None
        else None
    )
    return discount_cents, tax, deposit_cents, percent


def insert_estimate(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    branch_id: int,
    title: str,
    valid_until: str,
    discount_cents: int,
    tax_rate_bps: int,
    deposit_cents: int | None,
    deposit_percent_bps: int | None,
    notes: str | None,
    detail: str,
) -> int:
    """Insert one draft estimate and audit it; creation and revision share it."""
    return insert_audited(
        store,
        "INSERT INTO estimates (animal_id, branch_id, title, valid_until,"
        " discount_cents, tax_rate_bps, deposit_cents,"
        " deposit_percent_bps, notes, created_by, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            animal_id,
            branch_id,
            title,
            valid_until,
            discount_cents,
            tax_rate_bps,
            deposit_cents,
            deposit_percent_bps,
            notes,
            actor,
            now_iso(),
        ),
        actor=actor,
        action="create",
        entity="estimate",
        detail=detail,
    )


def create_estimate(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    title: str,
    valid_until: str,
    branch: str | int | None = None,
    discount: str = "0",
    tax_rate_bps: int = 0,
    deposit: str | None = None,
    deposit_percent_bps: int | None = None,
    notes: str | None = None,
) -> Estimate:
    actor = require_actor(actor)
    clean_title = require_text(title, field="title", max_length=200)
    valid = parse_date(valid_until, field="valid until")
    if valid < utc_today():
        raise ValidationError("valid until must not be in the past")
    discount_cents, tax, deposit_cents, percent = _terms(
        discount=discount,
        tax_rate_bps=tax_rate_bps,
        deposit=deposit,
        deposit_percent_bps=deposit_percent_bps,
    )
    clean_notes = optional_text(notes, field="notes", max_length=1000)
    with store.transaction():
        get_animal(store, animal_id)
        require_living_animal(store, animal_id, what="estimate")
        site = resolve_branch(store, branch, require_active=True)
        estimate_id = insert_estimate(
            store,
            actor=actor,
            animal_id=animal_id,
            branch_id=site["id"],
            title=clean_title,
            valid_until=valid.isoformat(),
            discount_cents=discount_cents,
            tax_rate_bps=tax,
            deposit_cents=deposit_cents,
            deposit_percent_bps=percent,
            notes=clean_notes,
            detail=f"{site['code']} {clean_title}",
        )
    return get_estimate(store, estimate_id)


def list_estimates(
    store: Store,
    *,
    animal_id: int | None = None,
    owner_id: int | None = None,
    branch: str | int | None = None,
    status: str | None = None,
    created_by: str | None = None,
    limit: int = 200,
) -> list[Estimate]:
    if animal_id is not None:
        get_animal(store, animal_id)
    if owner_id is not None:
        require_positive_id(owner_id, field="owner id")
    require_choice(status, EFFECTIVE_STATUSES, field="status", include_value=False)
    creator = optional_text(created_by, field="created by", max_length=80)
    return fetch_filtered(
        store,
        ESTIMATE_SELECT,
        {
            "animal_id": ("t.animal_id = :animal_id", animal_id),
            "owner_id": ("a.owner_id = :owner_id", owner_id),
            "branch_id": ("t.branch_id = :branch_id", branch_filter_id(store, branch)),
            "status": ("t.effective_status = :status", status),
            "created_by": ("t.created_by = :created_by", creator),
        },
        order="t.id DESC",
        convert=estimate_from_row,
        limit=limit,
    )
