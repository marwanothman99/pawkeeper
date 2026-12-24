"""Client credit accounts and aged-debt reporting.

Debt is never stored: every figure here derives in SQL from the
balances ``invoice_totals`` already derives from lines, payments,
credits and refunds, over issued-family invoices still owing
money. A credit account carries only the agreed limit, the terms
days ageing judges against (thirty when a client has no account),
and the active/on-hold/closed gate. Holding an account never
blocks clinical care or even invoicing; it is flagged by the
quality registry when an invoice is issued to a held client, so
the decision stays a human one. An invoice's branch is its
anchor's branch - the visit veterinarian's, the appointment
room's, the boarding kennel's or the surgery theatre's - and an
unanchored invoice belongs to the main branch, so branch debt
always sums to the network's.
"""

from __future__ import annotations

from pawkeeper.common import (
    audit_now,
    fetch_filtered,
    fetch_result,
    insert_created,
    mutating,
    now_iso,
)
from pawkeeper.common_guards import audit_status
from pawkeeper.errors import InvalidStateError, NotFoundError, ValidationError
from pawkeeper.money import format_cents, parse_cents, require_non_negative
from pawkeeper.registry import get_owner
from pawkeeper.results_credit import CreditAccount, credit_account_from_row
from pawkeeper.store import Store
from pawkeeper.validation import (
    optional_text,
    require_bounded_int,
    require_choice,
    require_positive_id,
    require_text,
)

ACCOUNT_STATUSES = ("active", "on_hold", "closed")
DEFAULT_TERMS_DAYS = 30
MAX_LIMIT_CENTS = 100_000_000
MAX_TERMS_DAYS = 365

# The one debt definition every credit figure shares: issued-family
# invoices (the status invoice_totals derives) still owing money.
DEBT_WHERE = "t.status IN ('issued', 'partially_paid') AND t.balance_cents > 0"
_DEBT_SUBQUERY = (
    "(SELECT COALESCE(SUM(t.balance_cents), 0) FROM invoices i"  # noqa: S608
    " JOIN invoice_totals t ON t.id = i.id"
    f" WHERE i.owner_id = ca.owner_id AND {DEBT_WHERE})"
)
_ACCOUNT_SELECT = (
    "SELECT ca.id, ca.owner_id, o.full_name AS owner_name,"  # noqa: S608
    " ca.credit_limit_cents, ca.terms_days, ca.status, ca.hold_reason,"
    f" ca.status_changed_at, {_DEBT_SUBQUERY} AS debt_cents,"
    " ca.created_by, ca.created_at FROM credit_accounts ca"
    " JOIN owners o ON o.id = ca.owner_id"
)


def owner_debt_cents(store: Store, owner_id: int) -> int:
    """One client's outstanding issued-invoice balance, in cents."""
    row = store.connection.execute(
        "SELECT COALESCE(SUM(t.balance_cents), 0) FROM invoices i"  # noqa: S608
        " JOIN invoice_totals t ON t.id = i.id"
        f" WHERE i.owner_id = ? AND {DEBT_WHERE}",
        (owner_id,),
    ).fetchone()
    return int(row[0])


def require_owner_debt(store: Store, owner_id: int) -> int:
    """The client's debt, refusing the chase or plan with none to pursue."""
    debt = owner_debt_cents(store, owner_id)
    if debt <= 0:
        raise InvalidStateError(f"owner {owner_id} has no outstanding debt")
    return debt


def get_credit_account(store: Store, owner_id: int) -> CreditAccount:
    require_positive_id(owner_id, field="owner id")
    return fetch_result(
        store,
        _ACCOUNT_SELECT + " WHERE ca.owner_id = ?",
        (owner_id,),
        missing=f"owner {owner_id} has no credit account",
        convert=credit_account_from_row,
    )


def _existing_account(store: Store, owner_id: int) -> CreditAccount | None:
    try:
        return get_credit_account(store, owner_id)
    except NotFoundError:
        return None


@mutating
def set_credit_account(
    store: Store, *, actor: str, owner_id: int, credit_limit: str, terms_days: int = 30
) -> CreditAccount:
    """Create a client's credit account, or revise its limit and terms."""
    limit = require_non_negative(
        parse_cents(credit_limit, field="credit limit"), field="credit limit"
    )
    if limit > MAX_LIMIT_CENTS:
        raise ValidationError(f"credit limit must be at most {format_cents(MAX_LIMIT_CENTS)}")
    terms = require_bounded_int(terms_days, field="terms days", minimum=0, maximum=MAX_TERMS_DAYS)
    get_owner(store, owner_id)
    existing = _existing_account(store, owner_id)
    if existing is not None and existing["status"] == "closed":
        raise InvalidStateError(f"owner {owner_id}'s credit account is closed")
    detail = f"limit {format_cents(limit)}, terms {terms} days"
    if existing is None:
        insert_created(
            store,
            "INSERT INTO credit_accounts (owner_id, credit_limit_cents, terms_days,"
            " status, status_changed_at, created_by, created_at)"
            " VALUES (?, ?, ?, 'active', ?, ?, ?)",
            (owner_id, limit, terms, now_iso(), actor, now_iso()),
            actor=actor,
            entity="credit_account",
            detail=detail,
        )
    else:
        store.connection.execute(
            "UPDATE credit_accounts SET credit_limit_cents = ?, terms_days = ? WHERE id = ?",
            (limit, terms, existing["id"]),
        )
        audit_now(store, actor, "update", "credit_account", existing["id"], detail)
    return get_credit_account(store, owner_id)


@mutating
def change_credit_status(
    store: Store, *, actor: str, owner_id: int, new_status: str, reason: str | None = None
) -> CreditAccount:
    """Hold, release or close an account; closing needs no debt or open plan."""
    require_choice(new_status, ACCOUNT_STATUSES, field="status", include_value=False)
    hold_reason = (
        require_text(reason or "", field="hold reason", max_length=500)
        if new_status == "on_hold"
        else optional_text(reason, field="reason", max_length=500)
    )
    if new_status != "on_hold" and hold_reason is not None:
        raise ValidationError("only a hold takes a reason")
    account = get_credit_account(store, owner_id)
    allowed = {"active": ("on_hold", "closed"), "on_hold": ("active", "closed"), "closed": ()}
    if new_status not in allowed[account["status"]]:
        raise InvalidStateError(
            f"credit account for owner {owner_id} is {account['status']}"
            f" and cannot become {new_status}"
        )
    if new_status == "closed":
        if account["debt_cents"] > 0:
            raise InvalidStateError(
                f"owner {owner_id} still owes {account['debt']}; the account cannot close"
            )
        open_plan = store.connection.execute(
            "SELECT COUNT(*) FROM payment_plans WHERE owner_id = ? AND status = 'active'",
            (owner_id,),
        ).fetchone()[0]
        if int(open_plan):
            raise InvalidStateError(f"owner {owner_id} has an open payment plan")
    store.connection.execute(
        "UPDATE credit_accounts SET status = ?, hold_reason = ?, status_changed_at = ?"
        " WHERE id = ?",
        (new_status, hold_reason, now_iso(), account["id"]),
    )
    audit_status(store, actor, "credit_account", account["id"], account["status"], new_status)
    if hold_reason:
        audit_now(store, actor, "hold", "credit_account", account["id"], hold_reason)
    return get_credit_account(store, owner_id)


def list_credit_accounts(
    store: Store, *, status: str | None = None, limit: int = 200
) -> list[CreditAccount]:
    require_choice(status, ACCOUNT_STATUSES, field="status", include_value=False)
    return fetch_filtered(
        store,
        _ACCOUNT_SELECT,
        {"status": ("ca.status = :status", status)},
        order="o.full_name, ca.id",
        convert=credit_account_from_row,
        limit=limit,
    )


def over_limit_accounts(store: Store, *, limit: int = 200) -> list[CreditAccount]:
    """Open accounts whose derived debt exceeds the agreed limit."""
    return fetch_filtered(
        store,
        f"SELECT * FROM ({_ACCOUNT_SELECT})",  # noqa: S608 - closed literal select
        {},
        order="debt_cents - credit_limit_cents DESC, id",
        convert=credit_account_from_row,
        limit=limit,
        extra_where=("status IN ('active', 'on_hold')", "debt_cents > credit_limit_cents"),
    )
