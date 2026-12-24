"""Data-quality checks: billing, insurance and stock consistency.

Money states the domain refuses (overpayment, discount past the
subtotal, payouts past approval) are written raw with the reason at
the call site; everything else seeds through creators.
"""

from __future__ import annotations

from pawkeeper.billing import add_invoice_line, create_invoice, issue_invoice
from pawkeeper.claim_lifecycle import submit_claim
from pawkeeper.claim_payouts import record_payout
from pawkeeper.inventory import create_medicine
from pawkeeper.payments import record_payment
from pawkeeper.registry import create_animal, create_owner
from pawkeeper.stock import receive_stock
from pawkeeper.store import Store
from tests.conftest import ACTOR, book_clinic_appointment, quality_findings, raw_sql
from tests.test_claim_payouts import approved_claim
from tests.test_claims import attach_required, draft_claim, issued_invoice
from tests.test_insurance import make_policy


def test_invoice_link_owner_mismatch(store: Store, clinic: dict[str, int]) -> None:
    appointment = book_clinic_appointment(store, clinic)
    invoice = create_invoice(store, actor=ACTOR, appointment_id=int(appointment["id"]))
    assert quality_findings(store, "invoice_link_owner_mismatch") == []
    other = create_owner(store, actor=ACTOR, full_name="Other", email="other@example.com")
    # Owner is derived from the appointment at creation; a disagreeing
    # owner can only be written raw.
    raw_sql(store, "UPDATE invoices SET owner_id = ? WHERE id = ?", (other["id"], invoice["id"]))
    findings = quality_findings(store, "invoice_link_owner_mismatch")
    assert [f["entity_id"] for f in findings] == [invoice["id"]]
    assert findings[0]["severity"] == "error"
    assert "appointment" in str(findings[0]["detail"])


def test_invoice_money_consistency_checks(store: Store, clinic: dict[str, int]) -> None:
    invoice_id = issued_invoice(store, clinic["owner_id"], [("Consult", "100.00")])
    for code in (
        "invoice_discount_exceeds_subtotal",
        "invoice_balance_negative",
        "invoice_status_balance_mismatch",
    ):
        assert quality_findings(store, code) == []
    record_payment(store, actor="cashier", invoice_id=invoice_id, amount="100.00", method="card")
    assert quality_findings(store, "invoice_status_balance_mismatch") == []
    # Overpayment is refused by the domain; raw simulates a bad import.
    raw_sql(
        store,
        "INSERT INTO payments (invoice_id, amount_cents, method, recorded_by,"
        " paid_at, created_at) VALUES (?, 500, 'cash', 'import', ?, ?)",
        (invoice_id, "2026-05-01T00:00:00Z", "2026-05-01T00:00:00Z"),
    )
    negative = quality_findings(store, "invoice_balance_negative")
    assert [f["entity_id"] for f in negative] == [invoice_id]
    assert "-500c" in str(negative[0]["detail"])
    # Status derives from the ledger in invoice_totals, so an
    # overpaid invoice is simply paid with a negative balance; the
    # mismatch check now names money against draft/void gates.
    assert quality_findings(store, "invoice_status_balance_mismatch") == []
    draft = create_invoice(store, actor=ACTOR, owner_id=clinic["owner_id"])
    # Payments need an issued invoice; raw simulates a bad import.
    raw_sql(
        store,
        "INSERT INTO payments (invoice_id, amount_cents, method, recorded_by,"
        " paid_at, created_at) VALUES (?, 500, 'cash', 'import', ?, ?)",
        (draft["id"], "2026-05-01T00:00:00Z", "2026-05-01T00:00:00Z"),
    )
    mismatch = quality_findings(store, "invoice_status_balance_mismatch")
    assert [f["entity_id"] for f in mismatch] == [draft["id"]]

    discounted = create_invoice(store, actor=ACTOR, owner_id=clinic["owner_id"], discount="50.00")
    add_invoice_line(
        store,
        actor=ACTOR,
        invoice_id=int(discounted["id"]),
        description="Bandage",
        unit_price="10.00",
    )
    findings = quality_findings(store, "invoice_discount_exceeds_subtotal")
    assert [f["entity_id"] for f in findings] == [discounted["id"]]


def test_invoice_draft_stale_and_dangling_price_code(store: Store, clinic: dict[str, int]) -> None:
    invoice = create_invoice(store, actor=ACTOR, owner_id=clinic["owner_id"])
    line = add_invoice_line(
        store,
        actor=ACTOR,
        invoice_id=int(invoice["id"]),
        description="Consult",
        unit_price="45.00",
    )
    assert quality_findings(store, "invoice_draft_stale") == []
    assert quality_findings(store, "invoice_line_dangling_price_code") == []
    # Ageing the draft and inventing a price code are both raw-only:
    # created_at is stamped by the domain and price codes validated.
    raw_sql(
        store,
        "UPDATE invoices SET created_at = '2026-01-01T00:00:00Z' WHERE id = ?",
        (invoice["id"],),
    )
    raw_sql(
        store,
        "UPDATE invoice_lines SET price_code = 'GONE' WHERE id = ?",
        (line["id"],),
    )
    assert [f["entity_id"] for f in quality_findings(store, "invoice_draft_stale")] == [
        invoice["id"]
    ]
    dangling = quality_findings(store, "invoice_line_dangling_price_code")
    assert len(dangling) == 1 and "GONE" in str(dangling[0]["detail"])
    issue_invoice(store, actor="manager", invoice_id=int(invoice["id"]))
    assert quality_findings(store, "invoice_draft_stale") == []


def test_claim_line_and_totals_mismatches(store: Store, clinic: dict[str, int]) -> None:
    detail = draft_claim(store, clinic, [("Surgery", "1000.00")])
    claim_id = int(detail["claim"]["id"])  # type: ignore[index]
    for code in (
        "claim_line_invoice_mismatch",
        "claim_line_amount_exceeds_line",
        "claim_totals_mismatch",
        "claim_policy_animal_mismatch",
    ):
        assert quality_findings(store, code) == []
    other_invoice = issued_invoice(store, clinic["owner_id"], [("Bandage", "10.00")])
    # Claim lines are built from invoice lines by the domain; pointing
    # one at another invoice and inflating it are raw-only corruption.
    raw_sql(
        store, "UPDATE claim_lines SET invoice_id = ? WHERE claim_id = ?", (other_invoice, claim_id)
    )
    assert len(quality_findings(store, "claim_line_invoice_mismatch")) == 1
    raw_sql(store, "UPDATE claim_lines SET amount_cents = 200000 WHERE claim_id = ?", (claim_id,))
    assert len(quality_findings(store, "claim_line_amount_exceeds_line")) == 1
    totals = quality_findings(store, "claim_totals_mismatch")
    assert [f["entity_id"] for f in totals] == [claim_id]
    # A visit for another animal cannot attach through the domain.
    other = create_animal(
        store, actor=ACTOR, owner_id=clinic["owner_id"], name="Other", species="cat"
    )
    raw_sql(
        store,
        "INSERT INTO visits (animal_id, veterinarian_id, started_at, status,"
        " presenting_complaint, created_at) VALUES (?, ?, ?, 'closed', 'x', ?)",
        (other["id"], clinic["veterinarian_id"], "2026-03-01T09:00:00Z", "2026-03-01T09:00:00Z"),
    )
    visit_id = store.connection.execute("SELECT MAX(id) FROM visits").fetchone()[0]
    raw_sql(store, "UPDATE claims SET visit_id = ? WHERE id = ?", (visit_id, claim_id))
    assert len(quality_findings(store, "claim_policy_animal_mismatch")) == 1


def test_claim_ageing_and_policy_past_end(store: Store, clinic: dict[str, int]) -> None:
    detail = draft_claim(store, clinic, [("Surgery", "1000.00")])
    claim_id = int(detail["claim"]["id"])  # type: ignore[index]
    attach_required(store, claim_id)
    submit_claim(store, actor=ACTOR, claim_id=claim_id, submitted_at="2026-03-03T09:00:00Z")
    ageing = quality_findings(store, "claim_submitted_ageing")
    assert [f["entity_id"] for f in ageing] == [claim_id]
    # A wider threshold makes the same claim unremarkable.
    from pawkeeper.quality import run_quality

    wide = run_quality(
        store,
        as_of="2026-06-01T12:00:00Z",
        checks=["claim_submitted_ageing"],
        claim_ageing_days=365,
    )
    assert wide["findings"] == []

    policy = make_policy(
        store,
        clinic,
        insurer_name="ShortCover",
        policy_number="SC-1",
        starts_on="2025-01-01",
        ends_on="2025-12-31",
    )
    findings = quality_findings(store, "policy_active_past_end")
    assert [f["entity_id"] for f in findings] == [policy["policy"]["id"]]  # type: ignore[index]


def test_claim_payout_mismatches(store: Store, clinic: dict[str, int]) -> None:
    claim_id, invoice_id = approved_claim(store, clinic)
    record_payout(
        store,
        actor="cashier",
        claim_id=claim_id,
        invoice_id=invoice_id,
        amount="630.00",
        reference="ins-1",
        paid_at="2026-03-20T09:00:00Z",
    )
    assert quality_findings(store, "claim_payout_invoice_mismatch") == []
    assert quality_findings(store, "claim_payout_exceeds_approved") == []
    other_invoice = issued_invoice(store, clinic["owner_id"], [("Bandage", "10.00")])
    # Payouts settle claim invoices by construction; repointing one
    # and inflating it past approval are raw-only corruption.
    raw_sql(
        store,
        "UPDATE claim_payouts SET invoice_id = ? WHERE claim_id = ?",
        (other_invoice, claim_id),
    )
    assert len(quality_findings(store, "claim_payout_invoice_mismatch")) == 1
    raw_sql(store, "UPDATE claim_payouts SET amount_cents = 70000 WHERE claim_id = ?", (claim_id,))
    exceeds = quality_findings(store, "claim_payout_exceeds_approved")
    assert [f["entity_id"] for f in exceeds] == [claim_id]


def test_stock_ledger_chain_and_expiry(store: Store, clinic: dict[str, int]) -> None:
    create_medicine(store, actor=ACTOR, sku="AMOX", name="Amoxicillin", unit="tablet")
    receive_stock(store, actor=ACTOR, sku="AMOX", lot="L1", expires_on="2027-06-01", quantity=10)
    for code in (
        "stock_batch_ledger_mismatch",
        "stock_balance_chain_break",
        "stock_batch_expired_on_hand",
        "controlled_balance_break",
    ):
        assert quality_findings(store, code) == []
    # On-hand only moves through ledger movements; editing it raw is
    # exactly the tampering the recompute exists to catch.
    raw_sql(store, "UPDATE medicine_batches SET quantity_on_hand = 7")
    ledger = quality_findings(store, "stock_batch_ledger_mismatch")
    assert len(ledger) == 1 and "on hand 7" in str(ledger[0]["detail"])
    raw_sql(store, "UPDATE medicine_batches SET quantity_on_hand = 10, expires_on = '2026-01-01'")
    assert quality_findings(store, "stock_batch_ledger_mismatch") == []
    assert len(quality_findings(store, "stock_batch_expired_on_hand")) == 1
    raw_sql(store, "UPDATE stock_movements SET balance_after = 9")
    chain = quality_findings(store, "stock_balance_chain_break")
    assert len(chain) == 1 and chain[0]["entity"] == "stock_movement"


def test_controlled_balance_break_reuses_proof(store: Store, clinic: dict[str, int]) -> None:
    create_medicine(
        store, actor=ACTOR, sku="MORPH", name="Morphine", unit="ampoule", controlled=True
    )
    receive_stock(
        store,
        actor=ACTOR,
        sku="MORPH",
        lot="C1",
        expires_on="2027-06-01",
        quantity=5,
        witness="nurse-witness",
    )
    assert quality_findings(store, "controlled_balance_break") == []
    # The generic chain check excludes controlled medicines, so the
    # break is reported once, by the controlled proof.
    raw_sql(store, "UPDATE stock_movements SET balance_after = 4")
    findings = quality_findings(store, "controlled_balance_break")
    assert len(findings) >= 1
    assert all(f["severity"] == "error" for f in findings)
    assert quality_findings(store, "stock_balance_chain_break") == []
