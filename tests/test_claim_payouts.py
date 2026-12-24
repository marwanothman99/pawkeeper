"""Payout reconciliation to invoices, plus ageing and insurer reports."""

from __future__ import annotations

import pytest

from pawkeeper.billing import get_invoice
from pawkeeper.claim_lifecycle import close_claim, decide_claim, review_claim, submit_claim
from pawkeeper.claim_payouts import claim_ageing, insurer_summary, record_payout
from pawkeeper.claims import create_claim
from pawkeeper.errors import InvalidStateError, ValidationError
from pawkeeper.payments import record_payment
from pawkeeper.store import Store
from tests.conftest import ACTOR
from tests.test_claims import MANAGER, attach_required, draft_claim, issued_invoice

CASHIER = "cashier"


def approved_claim(store: Store, clinic: dict[str, int]) -> tuple[int, int]:
    detail = draft_claim(store, clinic, [("Surgery", "1000.00")])
    claim_id = int(detail["claim"]["id"])  # type: ignore[index]
    invoice_id = int(detail["lines"][0]["invoice_id"])  # type: ignore[index]
    attach_required(store, claim_id)
    submit_claim(store, actor=ACTOR, claim_id=claim_id, submitted_at="2026-03-03T09:00:00Z")
    review_claim(store, actor=MANAGER, claim_id=claim_id)
    decide_claim(
        store,
        actor=MANAGER,
        claim_id=claim_id,
        approved="630.00",
        decided_at="2026-03-13T09:00:00Z",
    )
    return claim_id, invoice_id


def test_payout_reduces_owner_balance_until_claim_paid(
    store: Store, clinic: dict[str, int]
) -> None:
    claim_id, invoice_id = approved_claim(store, clinic)
    with pytest.raises(InvalidStateError, match="segregation of duties"):
        record_payout(store, actor=ACTOR, claim_id=claim_id, invoice_id=invoice_id, amount="1.00")
    with pytest.raises(InvalidStateError, match="segregation of duties"):
        record_payout(store, actor=MANAGER, claim_id=claim_id, invoice_id=invoice_id, amount="1.00")
    with pytest.raises(ValidationError, match="exceeds the approved"):
        record_payout(
            store, actor=CASHIER, claim_id=claim_id, invoice_id=invoice_id, amount="630.01"
        )
    other_invoice = issued_invoice(store, clinic["owner_id"], [("Bandage", "10.00")])
    with pytest.raises(ValidationError, match="not part of claim"):
        record_payout(
            store, actor=CASHIER, claim_id=claim_id, invoice_id=other_invoice, amount="1.00"
        )
    first = record_payout(
        store,
        actor=CASHIER,
        claim_id=claim_id,
        invoice_id=invoice_id,
        amount="400.00",
        reference="ins-pay-1",
        paid_at="2026-03-20T09:00:00Z",
    )
    assert first["claim"]["status"] == "approved"
    assert first["claim"]["outstanding_approved_cents"] == 23000
    assert first["invoice"]["balance"] == "600.00"
    assert first["invoice"]["status"] == "partially_paid"
    second = record_payout(
        store,
        actor=CASHIER,
        claim_id=claim_id,
        invoice_id=invoice_id,
        amount="230.00",
        reference="ins-pay-2",
        paid_at="2026-03-21T09:00:00Z",
    )
    assert second["claim"]["status"] == "paid"
    assert second["claim"]["paid"] == "630.00"
    assert get_invoice(store, invoice_id)["balance"] == "370.00"
    payments = store.connection.execute(
        "SELECT method, amount_cents FROM payments ORDER BY id"
    ).fetchall()
    assert [(row[0], row[1]) for row in payments] == [("insurance", 40000), ("insurance", 23000)]
    assert close_claim(store, actor=MANAGER, claim_id=claim_id)["status"] == "closed"
    with pytest.raises(InvalidStateError, match="payouts need an approved"):
        record_payout(store, actor=CASHIER, claim_id=claim_id, invoice_id=invoice_id, amount="1.00")


def test_payout_cannot_overpay_invoice_balance(store: Store, clinic: dict[str, int]) -> None:
    claim_id, invoice_id = approved_claim(store, clinic)
    record_payment(store, actor=CASHIER, invoice_id=invoice_id, amount="500.00", method="card")
    with pytest.raises(ValidationError, match="exceeds the balance"):
        record_payout(
            store, actor="cashier-2", claim_id=claim_id, invoice_id=invoice_id, amount="630.00"
        )
    # Nothing half-committed: claim still fully outstanding.
    summary = insurer_summary(store)
    assert summary[0]["paid_cents"] == 0


def test_ageing_buckets_and_insurer_summary_exact(store: Store, clinic: dict[str, int]) -> None:
    claim_id, invoice_id = approved_claim(store, clinic)
    record_payout(
        store,
        actor=CASHIER,
        claim_id=claim_id,
        invoice_id=invoice_id,
        amount="130.00",
        reference="ins-pay-1",
        paid_at="2026-03-20T09:00:00Z",
    )
    ageing = claim_ageing(store, on_date="2026-05-02")  # 60 days after submission
    buckets = {row["bucket"]: row for row in ageing["buckets"]}
    assert buckets["31-60"]["claims"] == 1
    assert buckets["31-60"]["outstanding_cents"] == 50000
    assert buckets["0-30"]["claims"] == 0 and buckets["91+"]["claims"] == 0
    assert ageing["open_claims"] == 1 and ageing["outstanding_cents"] == 50000
    summary = insurer_summary(store, from_date="2026-03-01", to_date="2026-03-31")
    assert len(summary) == 1
    row = summary[0]
    assert row["insurer_name"] == "PetCover"
    assert (row["submitted"], row["decided"], row["approved_claims"], row["denied"]) == (1, 1, 1, 0)
    assert row["claimed_cents"] == 100000 and row["eligible_cents"] == 63000
    assert row["approved"] == "630.00" and row["paid"] == "130.00"
    assert row["approval_rate_bps"] == 10000
    assert row["avg_days_to_decision"] == 10.0
    assert insurer_summary(store, from_date="2026-04-01")[0]["submitted"] == 0
    with pytest.raises(ValidationError, match="before from date"):
        insurer_summary(store, from_date="2026-04-01", to_date="2026-03-01")


def test_multi_invoice_claim_payouts_split_by_invoice(store: Store, clinic: dict[str, int]) -> None:
    detail = draft_claim(store, clinic, [("Surgery", "600.00")])
    policy_id = int(detail["claim"]["policy_id"])  # type: ignore[index]
    # The draft above only seeds the policy; build the real claim on two invoices.
    first = issued_invoice(store, clinic["owner_id"], [("Surgery", "600.00")])
    second = issued_invoice(store, clinic["owner_id"], [("Physio", "400.00")])
    claim = create_claim(
        store,
        actor=ACTOR,
        policy_id=policy_id,
        invoice_ids=(first, second),
        incident_on="2026-03-01",
        description="surgery and physio",
    )
    claim_id = int(claim["claim"]["id"])  # type: ignore[index]
    assert claim["claim"]["eligible"] == "630.00"  # type: ignore[index]
    shares = {line["invoice_id"]: line["eligible_cents"] for line in claim["lines"]}  # type: ignore[union-attr]
    assert shares == {first: 37800, second: 25200}
    attach_required(store, claim_id)
    submit_claim(store, actor=ACTOR, claim_id=claim_id, submitted_at="2026-03-03T09:00:00Z")
    review_claim(store, actor=MANAGER, claim_id=claim_id)
    decide_claim(store, actor=MANAGER, claim_id=claim_id, approved="630.00")
    record_payout(store, actor=CASHIER, claim_id=claim_id, invoice_id=first, amount="378.00")
    done = record_payout(
        store, actor=CASHIER, claim_id=claim_id, invoice_id=second, amount="252.00"
    )
    assert done["claim"]["status"] == "paid"
    assert get_invoice(store, first)["balance"] == "222.00"
    assert get_invoice(store, second)["balance"] == "148.00"
