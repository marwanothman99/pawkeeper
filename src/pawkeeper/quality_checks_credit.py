"""Data-quality checks over credit control and debt management.

Debt derives from invoice balances, so these checks name the
pursuit gaps around it: debt more than ninety days past the
client's terms with no chase in thirty days, an active account
owing past its limit, a payment plan defaulted by an instalment
more than fourteen days overdue, and an invoice issued to a
client whose account is on hold - flagged, never blocked, so
clinical care and billing decisions stay human. None of the
findings belongs to one branch (clients are network-wide), so
all four are unscoped.
"""

from __future__ import annotations

from pawkeeper.credit_control import DEBT_WHERE, DEFAULT_TERMS_DAYS
from pawkeeper.quality_types import CheckSpec, unscoped_check

CHECKS: tuple[CheckSpec, ...] = (
    unscoped_check(
        "debt_90_plus_no_recent_chase",
        "warning",
        "owner",
        "Debt over 90 days past terms with no chase in 30 days",
        "SELECT o.id AS entity_id,"  # noqa: S608
        " o.full_name || ' owes debt over 90 days past terms'"
        " || ' with no chase in 30 days' AS detail, NULL AS branch_id"
        " FROM owners o WHERE EXISTS (SELECT 1 FROM invoices i"
        "  JOIN invoice_totals t ON t.id = i.id"
        "  LEFT JOIN credit_accounts ca ON ca.owner_id = i.owner_id"
        f"  WHERE i.owner_id = o.id AND {DEBT_WHERE}"
        "  AND julianday(:today) - julianday(date(i.issued_at,"
        f"   '+' || COALESCE(ca.terms_days, {DEFAULT_TERMS_DAYS}) || ' days')) > 90)"
        " AND NOT EXISTS (SELECT 1 FROM debt_chases dc"
        "  WHERE dc.owner_id = o.id"
        "  AND date(dc.chased_at) >= date(:today, '-30 days'))",
        order="o.id",
    ),
    unscoped_check(
        "credit_over_limit_active",
        "warning",
        "credit_account",
        "Active credit accounts owing past their limit",
        "SELECT id AS entity_id,"  # noqa: S608
        " 'owes ' || debt_cents || 'c against a limit of '"
        " || credit_limit_cents || 'c' AS detail, NULL AS branch_id"
        " FROM (SELECT ca.id, ca.credit_limit_cents,"
        "  COALESCE(SUM(t.balance_cents), 0) AS debt_cents"
        "  FROM credit_accounts ca"
        "  LEFT JOIN invoices i ON i.owner_id = ca.owner_id"
        "  LEFT JOIN invoice_totals t ON t.id = i.id"
        f"   AND {DEBT_WHERE}"
        "  WHERE ca.status = 'active' GROUP BY ca.id)"
        " WHERE debt_cents > credit_limit_cents",
        order="id",
    ),
    unscoped_check(
        "payment_plan_defaulted",
        "warning",
        "payment_plan",
        "Payment plans with an instalment over 14 days overdue",
        "SELECT id AS entity_id,"
        " 'instalment due ' || oldest_due || ' is over 14 days overdue'"
        " AS detail, NULL AS branch_id FROM (SELECT p.id,"
        "  MIN(pi.due_on) AS oldest_due FROM payment_plans p"
        "  JOIN payment_plan_instalments pi ON pi.plan_id = p.id"
        "  WHERE p.status = 'active' AND pi.paid_on IS NULL"
        "  AND pi.due_on < date(:today, '-14 days') GROUP BY p.id)"
        " WHERE oldest_due IS NOT NULL",
        order="id",
    ),
    unscoped_check(
        "credit_hold_invoice_issued",
        "warning",
        "invoice",
        "Invoices issued while the client's credit account is on hold",
        "SELECT i.id AS entity_id,"
        " 'issued ' || i.issued_at || ' while the account is on hold: '"
        " || ca.hold_reason AS detail, NULL AS branch_id"
        " FROM invoices i JOIN credit_accounts ca ON ca.owner_id = i.owner_id"
        " JOIN invoice_totals t ON t.id = i.id"
        " WHERE ca.status = 'on_hold'"
        " AND t.status IN ('issued', 'partially_paid', 'paid')"
        " AND i.issued_at >= ca.status_changed_at",
        order="i.id",
    ),
)
