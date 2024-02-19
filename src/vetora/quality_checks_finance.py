"""Data-quality checks over billing, insurance and stock.

Money checks recompute from the ledger rows in SQL (the
``invoice_totals`` view already derives totals from lines, payments,
credits and refunds, so a stored status that disagrees with the
derived balance is exactly the inconsistency worth naming). Stock
checks recompute batch quantities from the movement ledger; the
controlled subset reuses the register balance proof rather than
re-deriving it, and the generic chain check excludes controlled
medicines so a break is reported once, by the stricter proof.
"""

from __future__ import annotations

from datetime import timedelta

from vetora.controlled_audit import balance_findings
from vetora.quality_types import CheckSpec, ProbeFinding, QualityContext
from vetora.store import Store
from vetora.validation import format_instant


def _controlled_balance(store: Store, context: QualityContext) -> list[ProbeFinding]:
    """Surface the controlled register proof as quality findings."""
    end = format_instant(context.as_of + timedelta(seconds=1))
    findings: list[ProbeFinding] = []
    for row in balance_findings(store, end, context.branch_id, None):
        if row["finding"] == "balance_break":
            findings.append(
                (
                    "stock_movement",
                    int(row["movement_id"]),
                    f"controlled {row['sku']} lot {row['lot']} balance_after"
                    f" {row['balance_after']} != expected {row['expected_balance']}",
                    int(row["branch_id"]),
                )
            )
        else:
            findings.append(
                (
                    "medicine_batch",
                    int(row["batch_id"]),
                    f"controlled {row['sku']} lot {row['lot']} on hand"
                    f" {row['quantity_on_hand']} != last recorded balance"
                    f" {row['last_recorded_balance']}",
                    int(row["branch_id"]),
                )
            )
    return findings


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
        description="Stored invoice status disagrees with the derived balance",
        sql=(
            "SELECT id AS entity_id,"
            " 'status ' || status || ' but balance is ' || balance_cents"
            " || 'c of ' || total_cents || 'c' AS detail, NULL AS branch_id"
            " FROM invoice_totals WHERE :branch_id IS NULL AND ("
            " (status = 'paid' AND balance_cents != 0)"
            " OR (status = 'issued' AND total_cents > 0 AND balance_cents = 0)"
            " OR (status = 'partially_paid'"
            "     AND (balance_cents <= 0 OR balance_cents >= total_cents))"
            " OR (status = 'draft' AND paid_cents > 0))"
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
        code="stock_batch_ledger_mismatch",
        severity="error",
        entity="medicine_batch",
        description="Batch on-hand quantity disagrees with the movement ledger sum",
        branch_scoped=True,
        sql=(
            "SELECT b.id AS entity_id,"
            " m.sku || ' lot ' || b.lot || ' on hand ' || b.quantity_on_hand"
            " || ' but movements sum to '"
            " || COALESCE(SUM(s.quantity_delta), 0) AS detail,"
            " b.branch_id AS branch_id FROM medicine_batches b"
            " JOIN medicines m ON m.id = b.medicine_id"
            " LEFT JOIN stock_movements s ON s.batch_id = b.id"
            " WHERE (:branch_id IS NULL OR b.branch_id = :branch_id)"
            " GROUP BY b.id, m.sku, b.lot, b.quantity_on_hand, b.branch_id"
            " HAVING b.quantity_on_hand != COALESCE(SUM(s.quantity_delta), 0)"
            " ORDER BY b.id"
        ),
    ),
    CheckSpec(
        code="stock_balance_chain_break",
        severity="error",
        entity="stock_movement",
        description="Non-controlled movement balance chain breaks",
        branch_scoped=True,
        sql=(
            "WITH chained AS ("
            " SELECT s.id AS movement_id, b.branch_id, m.sku, b.lot, s.balance_after,"
            " COALESCE(LAG(s.balance_after) OVER"
            "          (PARTITION BY s.batch_id ORDER BY s.id), 0)"
            "   + s.quantity_delta AS expected_balance"
            " FROM stock_movements s JOIN medicine_batches b ON b.id = s.batch_id"
            " JOIN medicines m ON m.id = b.medicine_id"
            " WHERE m.controlled = 0"
            " AND (:branch_id IS NULL OR b.branch_id = :branch_id))"
            " SELECT movement_id AS entity_id,"
            " sku || ' lot ' || lot || ' balance_after ' || balance_after"
            " || ' != expected ' || expected_balance AS detail,"
            " branch_id FROM chained WHERE balance_after != expected_balance"
            " ORDER BY movement_id"
        ),
    ),
    CheckSpec(
        code="controlled_balance_break",
        severity="error",
        entity="medicine_batch",
        description="Controlled register balance proof breaks (shared proof)",
        branch_scoped=True,
        probe=_controlled_balance,
    ),
    CheckSpec(
        code="stock_batch_expired_on_hand",
        severity="warning",
        entity="medicine_batch",
        description="Expired batches still holding stock",
        branch_scoped=True,
        sql=(
            "SELECT b.id AS entity_id,"
            " m.sku || ' lot ' || b.lot || ' expired ' || b.expires_on"
            " || ' with ' || b.quantity_on_hand || ' on hand' AS detail,"
            " b.branch_id AS branch_id FROM medicine_batches b"
            " JOIN medicines m ON m.id = b.medicine_id"
            " WHERE b.expires_on < :today AND b.quantity_on_hand > 0"
            " AND (:branch_id IS NULL OR b.branch_id = :branch_id) ORDER BY b.id"
        ),
    ),
)
