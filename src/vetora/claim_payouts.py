"""Claim payout reconciliation and insurer reporting.

A payout is money from the insurer applied to one of the claim's
invoices: it is recorded as a payment with method ``insurance``
through the same path as any payment (so the owner balance falls and
overpaying the invoice refuses), and linked back to the claim in
``claim_payouts``. Cumulative payouts cannot exceed the approved
amount; when they reach it the claim becomes ``paid``. Segregation is
pairwise: the payout recorder is neither the claim creator nor the
person who recorded the insurer's decision (and, via payments, not
the invoice issuer either).
"""

from __future__ import annotations

from typing import Any

from vetora.claims import claim_detail, get_claim
from vetora.common import insert_or_conflict, now_iso, row_dict
from vetora.errors import InvalidStateError, ValidationError
from vetora.money import format_cents, parse_cents
from vetora.payments import record_payment
from vetora.store import Store
from vetora.validation import (
    format_instant,
    optional_text,
    parse_date,
    parse_instant,
    require_actor,
)


def record_payout(
    store: Store,
    *,
    actor: str,
    claim_id: int,
    invoice_id: int,
    amount: str,
    reference: str | None = None,
    paid_at: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    cents = parse_cents(amount, field="payout amount")
    if cents <= 0:
        raise ValidationError("payout amount must be positive")
    clean_reference = optional_text(reference, field="reference", max_length=120)
    stamp = format_instant(parse_instant(paid_at, field="paid at")) if paid_at else now_iso()
    with store.transaction():
        claim = get_claim(store, claim_id)
        if claim["status"] not in ("approved", "partially_approved"):
            raise InvalidStateError(
                f"claim {claim_id} is {claim['status']}; payouts need an approved claim"
            )
        if actor in (claim["created_by"], claim["decided_by"]):
            raise InvalidStateError(
                "segregation of duties: the payout recorder must differ from"
                " the claim creator and the decision recorder"
            )
        if stamp < str(claim["decided_at"]):
            raise ValidationError("paid at must not be before the insurer decision")
        on_claim = store.connection.execute(
            "SELECT COUNT(*) FROM claim_lines WHERE claim_id = ? AND invoice_id = ?",
            (claim_id, invoice_id),
        ).fetchone()[0]
        if not int(on_claim):
            raise ValidationError(f"invoice {invoice_id} is not part of claim {claim_id}")
        outstanding = int(claim["outstanding_approved_cents"])
        if cents > outstanding:
            raise ValidationError(
                f"payout {format_cents(cents)} exceeds the approved amount still"
                f" outstanding {format_cents(outstanding)}"
            )
        invoice = record_payment(
            store,
            actor=actor,
            invoice_id=invoice_id,
            amount=amount,
            method="insurance",
            reference=clean_reference,
            paid_at=stamp,
        )
        payout_id = insert_or_conflict(
            store,
            "INSERT INTO claim_payouts (claim_id, invoice_id, payment_id,"
            " amount_cents, recorded_by, paid_at, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (claim_id, invoice_id, invoice["payment_id"], cents, actor, stamp, now_iso()),
            conflict="that payment is already reconciled to a claim",
        )
        if cents == outstanding:
            store.connection.execute("UPDATE claims SET status = 'paid' WHERE id = ?", (claim_id,))
        store.audit(
            actor,
            "payout",
            "claim",
            claim_id,
            f"payout {payout_id}: {format_cents(cents)} to invoice {invoice_id}",
            now_iso(),
        )
    detail = claim_detail(store, claim_id)
    return {"payout_id": payout_id, "claim": detail["claim"], "invoice": invoice}


def claim_ageing(store: Store, *, on_date: str) -> dict[str, Any]:
    """Open claims bucketed by days since submission, exact in SQL."""
    parse_date(on_date, field="on date")
    rows = store.connection.execute(
        "WITH buckets(bucket, low, high) AS ("
        " VALUES ('0-30', 0, 30), ('31-60', 31, 60), ('61-90', 61, 90), ('91+', 91, NULL)"
        "), open_claims AS ("
        " SELECT *, CAST(julianday(date(?)) - julianday(date(submitted_at)) AS INTEGER)"
        "   AS age_days,"
        "  COALESCE(approved_cents, 0) - COALESCE((SELECT SUM(amount_cents)"
        "   FROM claim_payouts WHERE claim_id = claims.id), 0) AS outstanding_cents"
        " FROM claims WHERE status IN"
        "   ('submitted', 'under_review', 'approved', 'partially_approved')"
        ")"
        " SELECT b.bucket, COUNT(c.id) AS claims,"
        "  COALESCE(SUM(c.claimed_cents), 0) AS claimed_cents,"
        "  COALESCE(SUM(c.eligible_cents), 0) AS eligible_cents,"
        "  COALESCE(SUM(c.approved_cents), 0) AS approved_cents,"
        "  COALESCE(SUM(c.outstanding_cents), 0) AS outstanding_cents"
        " FROM buckets b LEFT JOIN open_claims c"
        "   ON c.age_days >= b.low AND (b.high IS NULL OR c.age_days <= b.high)"
        " GROUP BY b.bucket, b.low ORDER BY b.low",
        (on_date,),
    ).fetchall()
    buckets = [row_dict(row) for row in rows]
    return {
        "on": on_date,
        "buckets": buckets,
        "open_claims": sum(int(row["claims"]) for row in buckets),
        "outstanding_cents": sum(int(row["outstanding_cents"]) for row in buckets),
    }


def _summary_row(row: Any) -> dict[str, Any]:
    item = row_dict(row)
    for key in ("decided", "approved_claims", "denied", "paid_claims"):
        item[key] = int(item[key] or 0)
    item["approved"] = format_cents(int(item["approved_cents"]))
    item["paid"] = format_cents(int(item["paid_cents"]))
    return item


def insurer_summary(
    store: Store, *, from_date: str | None = None, to_date: str | None = None
) -> list[dict[str, Any]]:
    """Per-insurer submitted/approved/paid, approval rate, decision lag.

    The optional period filters on the submission date; approval rate
    is basis points of decided claims approved in full or part, and
    average days to decision is submission to decision.
    """
    start = parse_date(from_date, field="from date").isoformat() if from_date else None
    end = parse_date(to_date, field="to date").isoformat() if to_date else None
    if start and end and end < start:
        raise ValidationError("to date must not be before from date")
    rows = store.connection.execute(
        "SELECT i.id AS insurer_id, i.name AS insurer_name,"
        " COUNT(c.id) AS submitted,"
        " SUM(CASE WHEN c.decided_at IS NOT NULL THEN 1 ELSE 0 END) AS decided,"
        " SUM(CASE WHEN c.approved_cents > 0 THEN 1 ELSE 0 END) AS approved_claims,"
        " SUM(CASE WHEN c.status = 'denied'"
        "   OR (c.status = 'closed' AND c.approved_cents = 0) THEN 1 ELSE 0 END) AS denied,"
        " SUM(CASE WHEN c.status = 'paid'"
        "   OR (c.status = 'closed' AND c.approved_cents > 0) THEN 1 ELSE 0 END) AS paid_claims,"
        " COALESCE(SUM(c.claimed_cents), 0) AS claimed_cents,"
        " COALESCE(SUM(c.eligible_cents), 0) AS eligible_cents,"
        " COALESCE(SUM(c.approved_cents), 0) AS approved_cents,"
        " COALESCE(SUM(paid.paid_cents), 0) AS paid_cents,"
        " CASE WHEN SUM(CASE WHEN c.decided_at IS NOT NULL THEN 1 ELSE 0 END) > 0"
        "   THEN SUM(CASE WHEN c.approved_cents > 0 THEN 1 ELSE 0 END) * 10000"
        "        / SUM(CASE WHEN c.decided_at IS NOT NULL THEN 1 ELSE 0 END)"
        "   END AS approval_rate_bps,"
        " ROUND(AVG(CASE WHEN c.decided_at IS NOT NULL"
        "   THEN julianday(c.decided_at) - julianday(c.submitted_at) END), 2)"
        "   AS avg_days_to_decision"
        " FROM insurers i"
        " LEFT JOIN policies p ON p.insurer_id = i.id"
        " LEFT JOIN claims c ON c.policy_id = p.id AND c.submitted_at IS NOT NULL"
        "   AND (? IS NULL OR date(c.submitted_at) >= ?)"
        "   AND (? IS NULL OR date(c.submitted_at) <= ?)"
        " LEFT JOIN (SELECT claim_id, SUM(amount_cents) AS paid_cents"
        "   FROM claim_payouts GROUP BY claim_id) paid ON paid.claim_id = c.id"
        " GROUP BY i.id, i.name ORDER BY i.name, i.id",
        (start, start, end, end),
    ).fetchall()
    return [_summary_row(row) for row in rows]
