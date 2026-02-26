"""Data-quality checks over billing and insurance.

Money checks recompute from the ledger rows in SQL (the
``invoice_totals`` view derives totals and the issued-family status
from lines, payments, credits and refunds, so money recorded
against a draft or void invoice - the two stored lifecycle gates -
is exactly the inconsistency worth naming). Claim
checks name lines, payouts and totals that disagree with the invoice
rows they claim against.
"""

from __future__ import annotations

from vetora.quality_types import CheckSpec

CHECKS: tuple[CheckSpec, ...] = (
    CheckSpec(
        code="invoice_link_owner_mismatch",
        severity="error",
        entity="invoice",
        description="Invoice owner disagrees with its visit/appointment/stay/case",
        branch_scoped=True,
        sql=(
            "SELECT i.id AS entity_id, 'visit belongs to another owner' AS detail,"
            " s.branch_id AS branch_id FROM invoices i"
            " JOIN visits v ON v.id = i.visit_id JOIN animals a ON a.id = v.animal_id"
            " JOIN staff s ON s.id = v.veterinarian_id WHERE a.owner_id != i.owner_id"
            " AND (:branch_id IS NULL OR s.branch_id = :branch_id)"
            " UNION ALL"
            " SELECT i.id, 'appointment belongs to another owner', r.branch_id"
            " FROM invoices i JOIN appointments ap ON ap.id = i.appointment_id"
            " JOIN animals a ON a.id = ap.animal_id JOIN rooms r ON r.id = ap.room_id"
            " WHERE a.owner_id != i.owner_id"
            " AND (:branch_id IS NULL OR r.branch_id = :branch_id)"
            " UNION ALL"
            " SELECT i.id, 'boarding stay belongs to another owner', k.branch_id"
            " FROM invoices i JOIN boarding_stays b ON b.id = i.boarding_stay_id"
            " JOIN animals a ON a.id = b.animal_id JOIN kennels k ON k.id = b.kennel_id"
            " WHERE a.owner_id != i.owner_id"
            " AND (:branch_id IS NULL OR k.branch_id = :branch_id)"
            " UNION ALL"
            " SELECT i.id, 'surgery case belongs to another owner', r.branch_id"
            " FROM invoices i JOIN surgery_cases c ON c.id = i.surgery_case_id"
            " JOIN animals a ON a.id = c.animal_id JOIN rooms r ON r.id = c.theatre_room_id"
            " WHERE a.owner_id != i.owner_id"
            " AND (:branch_id IS NULL OR r.branch_id = :branch_id)"
            " ORDER BY entity_id"
        ),
    ),
    CheckSpec(
        code="invoice_discount_exceeds_subtotal",
        severity="error",
        entity="invoice",
        description="Discount larger than the invoice subtotal",
        sql=(
            "SELECT id AS entity_id,"
            " 'discount ' || discount_cents || 'c exceeds subtotal '"
            " || subtotal_cents || 'c' AS detail, NULL AS branch_id"
            " FROM invoice_totals WHERE discount_cents > subtotal_cents"
            " AND :branch_id IS NULL ORDER BY id"
        ),
    ),
    CheckSpec(
        code="invoice_balance_negative",
        severity="error",
        entity="invoice",
        description="Payments and credits exceed the invoice total",
        sql=(
            "SELECT id AS entity_id,"
            " 'balance is ' || balance_cents || 'c on a ' || status || ' invoice'"
            " AS detail, NULL AS branch_id FROM invoice_totals"
            " WHERE balance_cents < 0 AND status != 'void' AND :branch_id IS NULL"
            " ORDER BY id"
        ),
    ),
    CheckSpec(
        code="invoice_status_balance_mismatch",
        severity="error",
        entity="invoice",
        description="Money recorded against a draft or void invoice",
        sql=(
            "SELECT id AS entity_id,"
            " 'status ' || status || ' but paid is ' || paid_cents"
            " || 'c, credited ' || credited_cents || 'c, refunded '"
            " || refunded_cents || 'c' AS detail, NULL AS branch_id"
            " FROM invoice_totals WHERE :branch_id IS NULL"
            " AND status IN ('draft', 'void')"
            " AND (paid_cents > 0 OR credited_cents > 0 OR refunded_cents > 0)"
            " ORDER BY id"
        ),
    ),
    CheckSpec(
        code="invoice_draft_stale",
        severity="info",
        entity="invoice",
        description="Draft invoices untouched for more than 30 days",
        sql=(
            "SELECT id AS entity_id,"
            " 'draft since ' || created_at AS detail, NULL AS branch_id"
            " FROM invoices WHERE status = 'draft' AND created_at < :draft_before"
            " AND :branch_id IS NULL ORDER BY id"
        ),
    ),
    CheckSpec(
        code="invoice_line_dangling_price_code",
        severity="warning",
        entity="invoice_line",
        description="Invoice lines priced with a code missing from the price list",
        sql=(
            "SELECT l.id AS entity_id,"
            " 'price code ' || l.price_code || ' is not on the price list' AS detail,"
            " NULL AS branch_id FROM invoice_lines l"
            " WHERE l.price_code IS NOT NULL AND NOT EXISTS"
            " (SELECT 1 FROM price_items p WHERE p.code = l.price_code)"
            " AND :branch_id IS NULL ORDER BY l.id"
        ),
    ),
    CheckSpec(
        code="claim_line_invoice_mismatch",
        severity="error",
        entity="claim_line",
        description="Claim line invoice disagrees with its invoice line's invoice",
        sql=(
            "SELECT cl.id AS entity_id,"
            " 'claim line names invoice ' || cl.invoice_id"
            " || ' but its line belongs to invoice ' || il.invoice_id AS detail,"
            " NULL AS branch_id FROM claim_lines cl"
            " JOIN invoice_lines il ON il.id = cl.invoice_line_id"
            " WHERE cl.invoice_id != il.invoice_id AND :branch_id IS NULL ORDER BY cl.id"
        ),
    ),
    CheckSpec(
        code="claim_line_amount_exceeds_line",
        severity="error",
        entity="claim_line",
        description="Claimed amount larger than the invoice line it claims",
        sql=(
            "SELECT cl.id AS entity_id,"
            " 'claims ' || cl.amount_cents || 'c of a '"
            " || (il.quantity * il.unit_cents) || 'c line' AS detail,"
            " NULL AS branch_id FROM claim_lines cl"
            " JOIN invoice_lines il ON il.id = cl.invoice_line_id"
            " WHERE cl.amount_cents > il.quantity * il.unit_cents"
            " AND :branch_id IS NULL ORDER BY cl.id"
        ),
    ),
    CheckSpec(
        code="claim_policy_animal_mismatch",
        severity="error",
        entity="claim",
        description="Claim visit is for a different animal than the policy covers",
        sql=(
            "SELECT c.id AS entity_id,"
            " 'visit animal disagrees with policy animal ' || p.animal_id AS detail,"
            " NULL AS branch_id FROM claims c"
            " JOIN policies p ON p.id = c.policy_id"
            " JOIN visits v ON v.id = c.visit_id"
            " WHERE v.animal_id != p.animal_id AND :branch_id IS NULL ORDER BY c.id"
        ),
    ),
    CheckSpec(
        code="claim_totals_mismatch",
        severity="error",
        entity="claim",
        description="Claim totals disagree with its lines or each other",
        sql=(
            "SELECT c.id AS entity_id,"
            " 'claimed ' || c.claimed_cents || 'c but lines sum to '"
            " || COALESCE(SUM(cl.amount_cents), 0) || 'c' AS detail,"
            " NULL AS branch_id FROM claims c"
            " LEFT JOIN claim_lines cl ON cl.claim_id = c.id"
            " WHERE :branch_id IS NULL"
            " GROUP BY c.id, c.claimed_cents"
            " HAVING c.claimed_cents != COALESCE(SUM(cl.amount_cents), 0)"
            " UNION ALL"
            " SELECT id, 'eligible ' || eligible_cents || 'c exceeds claimed '"
            " || claimed_cents || 'c', NULL FROM claims"
            " WHERE eligible_cents > claimed_cents AND :branch_id IS NULL"
            " UNION ALL"
            " SELECT id, 'approved ' || approved_cents || 'c exceeds eligible '"
            " || eligible_cents || 'c', NULL FROM claims"
            " WHERE approved_cents IS NOT NULL AND approved_cents > eligible_cents"
            " AND status IN ('approved', 'partially_approved', 'paid', 'closed')"
            " AND :branch_id IS NULL ORDER BY entity_id"
        ),
    ),
    CheckSpec(
        code="claim_payout_invoice_mismatch",
        severity="error",
        entity="claim_payout",
        description="Payout invoice disagrees with its payment's invoice",
        sql=(
            "SELECT cp.id AS entity_id,"
            " 'payout names invoice ' || cp.invoice_id"
            " || ' but its payment settled invoice ' || pay.invoice_id AS detail,"
            " NULL AS branch_id FROM claim_payouts cp"
            " JOIN payments pay ON pay.id = cp.payment_id"
            " WHERE cp.invoice_id != pay.invoice_id AND :branch_id IS NULL ORDER BY cp.id"
        ),
    ),
    CheckSpec(
        code="claim_payout_exceeds_approved",
        severity="error",
        entity="claim",
        description="Payouts exceed the approved claim amount",
        sql=(
            "SELECT c.id AS entity_id,"
            " 'paid out ' || SUM(cp.amount_cents) || 'c of approved '"
            " || c.approved_cents || 'c' AS detail, NULL AS branch_id"
            " FROM claims c JOIN claim_payouts cp ON cp.claim_id = c.id"
            " WHERE c.approved_cents IS NOT NULL AND :branch_id IS NULL"
            " GROUP BY c.id, c.approved_cents"
            " HAVING SUM(cp.amount_cents) > c.approved_cents ORDER BY c.id"
        ),
    ),
    CheckSpec(
        code="claim_submitted_ageing",
        severity="warning",
        entity="claim",
        description="Submitted claims awaiting a decision past the ageing threshold",
        sql=(
            "SELECT id AS entity_id,"
            " 'submitted ' || submitted_at || ' still ' || status AS detail,"
            " NULL AS branch_id FROM claims"
            " WHERE status IN ('submitted', 'under_review')"
            " AND submitted_at IS NOT NULL AND submitted_at < :claim_before"
            " AND :branch_id IS NULL ORDER BY id"
        ),
    ),
    CheckSpec(
        code="policy_active_past_end",
        severity="warning",
        entity="policy",
        description="Policies still active after their end date",
        repairable=True,
        sql=(
            "SELECT id AS entity_id,"
            " 'policy ' || policy_number || ' ended ' || ends_on"
            " || ' but is still active' AS detail, NULL AS branch_id"
            " FROM policies WHERE status = 'active' AND ends_on < :today"
            " AND :branch_id IS NULL ORDER BY id"
        ),
    ),
    CheckSpec(
        code="estimate_sent_expired",
        severity="warning",
        entity="estimate",
        description="Sent estimates past their validity still open",
        branch_scoped=True,
        sql=(
            "SELECT id AS entity_id,"
            " 'sent estimate valid until ' || valid_until"
            " || ' is still open' AS detail, branch_id"
            " FROM estimates WHERE status = 'sent' AND valid_until < :today"
            " AND (:branch_id IS NULL OR branch_id = :branch_id) ORDER BY id"
        ),
    ),
    CheckSpec(
        code="estimate_accepted_without_consent",
        severity="error",
        entity="estimate",
        description="Accepted estimates with no recorded client consent",
        branch_scoped=True,
        sql=(
            "SELECT e.id AS entity_id,"
            " 'accepted estimate has no consent record' AS detail,"
            " e.branch_id AS branch_id FROM estimates e"
            " WHERE e.status = 'accepted' AND NOT EXISTS"
            " (SELECT 1 FROM estimate_consents c WHERE c.estimate_id = e.id)"
            " AND (:branch_id IS NULL OR e.branch_id = :branch_id)"
            " ORDER BY e.id"
        ),
    ),
    CheckSpec(
        code="estimate_accepted_not_converted",
        severity="info",
        entity="estimate",
        description="Accepted estimates not converted to an invoice within 14 days",
        branch_scoped=True,
        sql=(
            "SELECT id AS entity_id,"
            " 'accepted ' || decided_at || ' not yet invoiced' AS detail,"
            " branch_id FROM estimates WHERE status = 'accepted'"
            " AND converted_invoice_id IS NULL"
            " AND decided_at IS NOT NULL AND decided_at < :estimate_before"
            " AND (:branch_id IS NULL OR branch_id = :branch_id) ORDER BY id"
        ),
    ),
    CheckSpec(
        code="estimate_deposit_overpaid",
        severity="error",
        entity="estimate",
        description="Deposit paid beyond the deposit due",
        branch_scoped=True,
        sql=(
            "SELECT id AS entity_id,"
            " 'deposit paid ' || deposit_paid_cents || 'c of due '"
            " || deposit_due_cents || 'c' AS detail, branch_id"
            " FROM estimate_totals WHERE deposit_paid_cents > deposit_due_cents"
            " AND (:branch_id IS NULL OR branch_id = :branch_id) ORDER BY id"
        ),
    ),
    CheckSpec(
        code="estimate_discount_exceeds_subtotal",
        severity="error",
        entity="estimate",
        description="Sent estimates whose discount exceeds the subtotal",
        branch_scoped=True,
        sql=(
            "SELECT id AS entity_id,"
            " 'discount ' || discount_cents || 'c exceeds subtotal '"
            " || subtotal_cents || 'c' AS detail, branch_id"
            " FROM estimate_totals WHERE status != 'draft'"
            " AND discount_cents > subtotal_cents"
            " AND (:branch_id IS NULL OR branch_id = :branch_id) ORDER BY id"
        ),
    ),
)
