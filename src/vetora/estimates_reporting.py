"""Estimate reporting: expiry, acceptance rates and invoice variance.

Summaries are set-based over an optional creation period: every
branch appears (zeroes included) and every creator who has ever
written an estimate appears, so a quiet branch or creator reads as
zero rather than vanishing. The acceptance rate is accepted over
decided (accepted plus declined); with nothing decided it is
``None``, not a flattering zero or hundred. Variance pairs each
converted estimate with the invoice it became, from the two totals
views, so estimate-versus-actual means the same money on both sides.
"""

from __future__ import annotations

from vetora.branches import branch_filter_id
from vetora.common import count_columns, fetch_limited, fetch_results
from vetora.estimates import ESTIMATE_SELECT
from vetora.results_estimates import (
    BranchAcceptance,
    CreatorAcceptance,
    EstimateVariance,
    ExpiringEstimate,
    branch_acceptance_from_row,
    creator_acceptance_from_row,
    expiring_estimate_from_row,
    variance_from_row,
)
from vetora.store import Store
from vetora.validation import optional_period_bounds, parse_as_of, require_bounded_int


def expiring_soon(
    store: Store,
    *,
    as_of: str | None = None,
    within_days: int = 7,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[ExpiringEstimate]:
    """Sent estimates whose validity ends within the window, soonest first."""
    within = require_bounded_int(within_days, field="within days", minimum=0, maximum=365)
    today = parse_as_of(as_of, limit=limit)
    return fetch_limited(
        store,
        "SELECT c.*, CAST(julianday(c.valid_until) - julianday(:today) AS INTEGER)"  # noqa: S608
        " AS days_remaining FROM (" + ESTIMATE_SELECT + ") c"
        " WHERE c.status = 'sent' AND c.valid_until >= :today"
        " AND c.valid_until <= date(:today, '+' || :within || ' days')"
        " AND (:branch IS NULL OR c.branch_id = :branch)"
        " ORDER BY c.valid_until, c.id",
        {"today": today.isoformat(), "within": within, "branch": branch_filter_id(store, branch)},
        expiring_estimate_from_row,
        limit,
    )


# The counts and money every acceptance summary shares; only the
# dimension (branch or creator) differs.
_COUNTS = (
    " COUNT(t.id) AS estimates,"
    + count_columns(
        "t",
        "status",
        (
            ("draft", "draft"),
            ("sent", "sent"),
            ("accepted", "accepted"),
            ("declined", "declined"),
            ("superseded", "superseded"),
        ),
    )
    + " COALESCE(SUM(t.status IN ('accepted', 'declined')), 0) AS decided,"
    " COALESCE(SUM(t.total_cents), 0) AS estimated_total_cents,"
    " COALESCE(SUM(CASE WHEN t.status = 'accepted' THEN t.total_cents END), 0)"
    " AS accepted_total_cents,"
    " COALESCE(SUM(t.deposit_due_cents), 0) AS deposit_due_cents,"
    " COALESCE(SUM(t.deposit_paid_cents), 0) AS deposit_paid_cents"
)
_IN_PERIOD = " AND (:start IS NULL OR (t.created_at >= :start AND t.created_at < :end))"


def branch_acceptance(
    store: Store, *, from_date: str | None = None, to_date: str | None = None
) -> list[BranchAcceptance]:
    """Acceptance per branch over the period, zeroes included."""
    start, end = optional_period_bounds(from_date, to_date)
    return fetch_results(
        store,
        "SELECT br.id AS branch_id, br.code AS branch_code,"  # noqa: S608
        + _COUNTS
        + " FROM branches br"
        " LEFT JOIN estimate_totals t ON t.branch_id = br.id"
        + _IN_PERIOD
        + " GROUP BY br.id ORDER BY br.code",
        {"start": start, "end": end},
        convert=branch_acceptance_from_row,
    )


def creator_acceptance(
    store: Store, *, from_date: str | None = None, to_date: str | None = None
) -> list[CreatorAcceptance]:
    """Acceptance per estimate creator over the period, zeroes included."""
    start, end = optional_period_bounds(from_date, to_date)
    return fetch_results(
        store,
        "SELECT creators.created_by,"  # noqa: S608
        + _COUNTS
        + " FROM (SELECT DISTINCT created_by FROM estimates) creators"
        " LEFT JOIN estimate_totals t ON t.created_by = creators.created_by"
        + _IN_PERIOD
        + " GROUP BY creators.created_by ORDER BY creators.created_by",
        {"start": start, "end": end},
        convert=creator_acceptance_from_row,
    )


def estimate_variance(
    store: Store,
    *,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[EstimateVariance]:
    """Converted estimates beside their invoice actuals, newest first."""
    return fetch_limited(
        store,
        "SELECT c.*, i.status AS invoice_status,"  # noqa: S608
        " i.subtotal_cents AS invoiced_subtotal_cents,"
        " i.tax_cents AS invoiced_tax_cents,"
        " i.total_cents AS invoiced_total_cents,"
        " i.paid_cents AS invoiced_paid_cents,"
        " i.balance_cents AS invoiced_balance_cents,"
        " i.total_cents - c.total_cents AS variance_cents"
        " FROM (" + ESTIMATE_SELECT + ") c"
        " JOIN invoice_totals i ON i.id = c.converted_invoice_id"
        " WHERE (:branch IS NULL OR c.branch_id = :branch)"
        " ORDER BY c.id DESC",
        {"branch": branch_filter_id(store, branch)},
        variance_from_row,
        limit,
    )
