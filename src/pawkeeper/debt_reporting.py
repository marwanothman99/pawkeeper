"""Aged-debt reporting per client and per branch.

Buckets judge each owing invoice against its due date - issued
date plus the client's credit terms, thirty days when no account
exists - as of a stated date, in one set-based query per report.
Branch attribution follows the invoice anchor (see
``credit_control``), with unanchored invoices on the main branch,
and branches owed nothing still appear with zeroes.
"""

from __future__ import annotations

from pawkeeper.branches import branch_filter_id
from pawkeeper.common import fetch_limited, fetch_results
from pawkeeper.credit_control import DEBT_WHERE, DEFAULT_TERMS_DAYS
from pawkeeper.registry import get_owner
from pawkeeper.results_credit import (
    AgedDebt,
    BranchDebt,
    aged_debt_from_row,
    branch_debt_from_row,
)
from pawkeeper.store import Store
from pawkeeper.validation import parse_as_of


def _bucket(condition: str, alias: str, balance: str, overdue: str) -> str:
    return (
        f"COALESCE(SUM(CASE WHEN {balance} IS NOT NULL AND ({condition})"
        f" THEN {balance} END), 0) AS {alias}"
    ).replace("OVERDUE", overdue)


def _bucket_columns(balance: str, overdue: str) -> str:
    """The five ageing buckets plus total, over one balance expression."""
    ranges = (
        ("current_cents", "OVERDUE IS NULL OR OVERDUE <= 0"),
        ("bucket_1_30_cents", "OVERDUE BETWEEN 1 AND 30"),
        ("bucket_31_60_cents", "OVERDUE BETWEEN 31 AND 60"),
        ("bucket_61_90_cents", "OVERDUE BETWEEN 61 AND 90"),
        ("bucket_90_plus_cents", "OVERDUE > 90"),
    )
    columns = [_bucket(condition, alias, balance, overdue) for alias, condition in ranges]
    columns.append(f"COALESCE(SUM({balance}), 0) AS total_cents")
    return ", ".join(columns)


def _overdue_days(issued_at: str, terms: str) -> str:
    return (
        f"CAST(julianday(:as_of) - julianday(date({issued_at},"
        f" '+' || {terms} || ' days')) AS INTEGER)"
    )


_AGED_SELECT = (
    "SELECT o.id AS owner_id, o.full_name AS owner_name,"  # noqa: S608
    f" COALESCE(ca.terms_days, {DEFAULT_TERMS_DAYS}) AS terms_days,"
    " COUNT(d.id) AS invoice_count, "
    + _bucket_columns(
        "d.balance_cents",
        _overdue_days("d.issued_at", f"COALESCE(ca.terms_days, {DEFAULT_TERMS_DAYS})"),
    )
    + ", :as_of AS as_of FROM owners o"  # noqa: S608
    " LEFT JOIN credit_accounts ca ON ca.owner_id = o.id"
    " LEFT JOIN (SELECT i.id, i.owner_id, i.issued_at, t.balance_cents"
    "  FROM invoices i JOIN invoice_totals t ON t.id = i.id"
    f"  WHERE {DEBT_WHERE}) d ON d.owner_id = o.id"
)


def aged_debt(store: Store, *, owner_id: int, as_of: str | None = None) -> AgedDebt:
    """One client's debt in ageing buckets; zeroes when nothing is owed."""
    get_owner(store, owner_id)
    rows = fetch_results(
        store,
        _AGED_SELECT + " WHERE o.id = :owner_id GROUP BY o.id",
        {"owner_id": owner_id, "as_of": parse_as_of(as_of).isoformat()},
        convert=aged_debt_from_row,
    )
    return rows[0]


def list_aged_debt(store: Store, *, as_of: str | None = None, limit: int = 200) -> list[AgedDebt]:
    """Every client owing money, largest debt first, buckets beside it."""
    return fetch_limited(
        store,
        _AGED_SELECT + " GROUP BY o.id HAVING total_cents > 0 ORDER BY total_cents DESC, o.id",
        {"as_of": parse_as_of(as_of).isoformat()},
        aged_debt_from_row,
        limit,
    )


_BRANCH_DEBT = (
    "(SELECT i.id, i.owner_id, i.issued_at, t.balance_cents,"  # noqa: S608
    f" COALESCE(ca.terms_days, {DEFAULT_TERMS_DAYS}) AS terms_days,"
    " COALESCE(vet.branch_id, room.branch_id, kennel.branch_id, theatre.branch_id,"
    "  (SELECT id FROM branches WHERE is_main = 1)) AS branch_id"
    " FROM invoices i JOIN invoice_totals t ON t.id = i.id"
    " LEFT JOIN credit_accounts ca ON ca.owner_id = i.owner_id"
    " LEFT JOIN visits v ON v.id = i.visit_id"
    " LEFT JOIN staff vet ON vet.id = v.veterinarian_id"
    " LEFT JOIN appointments ap ON ap.id = i.appointment_id"
    " LEFT JOIN rooms room ON room.id = ap.room_id"
    " LEFT JOIN boarding_stays bs ON bs.id = i.boarding_stay_id"
    " LEFT JOIN kennels kennel ON kennel.id = bs.kennel_id"
    " LEFT JOIN surgery_cases sc ON sc.id = i.surgery_case_id"
    " LEFT JOIN rooms theatre ON theatre.id = sc.theatre_room_id"
    f" WHERE {DEBT_WHERE})"
)


def branch_debt_summary(
    store: Store, *, as_of: str | None = None, branch: str | int | None = None
) -> list[BranchDebt]:
    """Debt ageing per branch, zero rows for branches owed nothing."""
    select = (
        "SELECT b.id AS branch_id, b.code AS branch_code, b.name AS branch_name,"  # noqa: S608
        " COUNT(DISTINCT d.owner_id) AS client_count, COUNT(d.id) AS invoice_count, "
        + _bucket_columns("d.balance_cents", _overdue_days("d.issued_at", "d.terms_days"))
        + ", :as_of AS as_of FROM branches b"
        f" LEFT JOIN {_BRANCH_DEBT} d ON d.branch_id = b.id"
        " WHERE (:branch_id IS NULL OR b.id = :branch_id)"
        " GROUP BY b.id ORDER BY b.code"
    )
    return fetch_results(
        store,
        select,
        {"as_of": parse_as_of(as_of).isoformat(), "branch_id": branch_filter_id(store, branch)},
        convert=branch_debt_from_row,
    )
