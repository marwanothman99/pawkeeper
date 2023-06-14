"""Credit notes, refunds and boarding billing."""

from __future__ import annotations

import pytest
from tests.conftest import ACTOR

from vetora.billing import (
    add_invoice_line,
    create_invoice,
    issue_invoice,
)
from vetora.boarding import create_kennel, reserve_stay
from vetora.errors import ConflictError, InvalidStateError, ValidationError
from vetora.invoice_drafts import invoice_from_boarding
from vetora.payments import issue_credit_note, record_payment, record_refund
from vetora.store import Store

ISSUER = "manager"
CASHIER = "cashier"


def issued_invoice(store: Store, clinic: dict[str, int], amount: str = "100.00") -> int:
    invoice = create_invoice(store, actor=ACTOR, owner_id=clinic["owner_id"])
    add_invoice_line(
        store,
        actor=ACTOR,
        invoice_id=int(invoice["id"]),
        description="consult",
        unit_price=amount,
    )
    issue_invoice(store, actor=ISSUER, invoice_id=int(invoice["id"]))
    return int(invoice["id"])


def test_credit_reduces_balance_and_refuses_excess(store: Store, clinic: dict[str, int]) -> None:
    invoice_id = issued_invoice(store, clinic)
    with pytest.raises(InvalidStateError, match="creator cannot credit"):
        issue_credit_note(
            store, actor=ACTOR, invoice_id=invoice_id, amount="10.00", reason="goodwill"
        )
    updated = issue_credit_note(
        store, actor=ISSUER, invoice_id=invoice_id, amount="25.00", reason="late start"
    )
    assert updated["credited"] == "25.00"
    assert updated["balance"] == "75.00"
    assert updated["status"] == "issued"
    with pytest.raises(ValidationError, match="exceeds the creditable"):
        issue_credit_note(
            store, actor=ISSUER, invoice_id=invoice_id, amount="80.00", reason="too much"
        )
    settled = issue_credit_note(
        store, actor=ISSUER, invoice_id=invoice_id, amount="75.00", reason="write-off"
    )
    assert settled["balance"] == "0.00"
    assert settled["status"] == "paid"


def test_refund_only_against_creditable_excess(store: Store, clinic: dict[str, int]) -> None:
    invoice_id = issued_invoice(store, clinic)
    record_payment(store, actor=CASHIER, invoice_id=invoice_id, amount="100.00", method="card")
    with pytest.raises(ValidationError, match="exceeds the refundable 0.00"):
        record_refund(store, actor=CASHIER, invoice_id=invoice_id, amount="10.00", method="card")
    issue_credit_note(
        store, actor=ISSUER, invoice_id=invoice_id, amount="30.00", reason="overcharged"
    )
    with pytest.raises(InvalidStateError, match="issuer cannot record its refunds"):
        record_refund(store, actor=ISSUER, invoice_id=invoice_id, amount="30.00", method="card")
    refunded = record_refund(
        store,
        actor=CASHIER,
        invoice_id=invoice_id,
        amount="30.00",
        method="card",
        reference="rf-1",
    )
    assert refunded["refunded"] == "30.00"
    assert refunded["balance"] == "0.00"
    assert refunded["status"] == "paid"


def test_boarding_invoice_prices_nights_once(store: Store, clinic: dict[str, int]) -> None:
    kennel = create_kennel(store, actor=ACTOR, name="Ward A", capacity=2)
    stay = reserve_stay(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        kennel_id=int(kennel["id"]),
        starts_at="2026-01-05T09:00:00Z",
        ends_at="2026-01-08T17:00:00Z",
    )
    detail = invoice_from_boarding(store, actor=ACTOR, stay_id=int(stay["id"]), unit_price="20.00")
    assert detail["invoice"]["boarding_stay_id"] == stay["id"]
    assert detail["lines"][0]["quantity"] == 3
    assert detail["invoice"]["total"] == "60.00"
    with pytest.raises(ConflictError, match="already has an invoice"):
        invoice_from_boarding(store, actor=ACTOR, stay_id=int(stay["id"]), unit_price="20.00")
