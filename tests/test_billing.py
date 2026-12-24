import pytest

from pawkeeper.billing import (
    add_invoice_line,
    create_invoice,
    invoice_detail,
    issue_invoice,
    list_invoices,
    void_invoice,
)
from pawkeeper.clinical import add_treatment, close_visit, open_visit, set_treatment_status
from pawkeeper.errors import ConflictError, InvalidStateError, ValidationError
from pawkeeper.invoice_drafts import invoice_from_visit
from pawkeeper.payments import record_payment
from pawkeeper.prices import create_price_item, deactivate_price_item, list_price_items
from pawkeeper.store import Store
from tests.conftest import ACTOR

CREATOR = "reception"
ISSUER = "manager"
CASHIER = "cashier"


def open_visit_for(store: Store, clinic: dict[str, int], complaint: str) -> dict[str, object]:
    return open_visit(
        store,
        actor=CREATOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=clinic["veterinarian_id"],
        started_at="2026-01-05T10:05:00Z",
        presenting_complaint=complaint,
    )


def complete_treatment(store: Store, clinic: dict[str, int], treatment_id: int) -> None:
    set_treatment_status(
        store,
        actor=CREATOR,
        treatment_id=treatment_id,
        status="done",
        performed_by=clinic["veterinarian_id"],
    )


def priced_visit(store: Store, clinic: dict[str, int]) -> int:
    create_price_item(store, actor=CREATOR, code="CONSULT", name="Consultation", unit_price="45.00")
    create_price_item(
        store, actor=CREATOR, code="IMG-HIP", name="Hip radiograph", unit_price="80.50"
    )
    visit = open_visit_for(store, clinic, "limping")
    for code, description in (("CONSULT", "consultation"), ("IMG-HIP", "hip radiograph")):
        treatment = add_treatment(
            store,
            actor=CREATOR,
            visit_id=int(visit["id"]),
            kind="procedure",
            description=description,
            price_code=code,
        )
        complete_treatment(store, clinic, int(treatment["id"]))
    close_visit(store, actor=CREATOR, visit_id=int(visit["id"]), ended_at="2026-01-05T10:45:00Z")
    return int(visit["id"])


def test_invoice_from_visit_totals_and_payments(store: Store, clinic: dict[str, int]) -> None:
    visit_id = priced_visit(store, clinic)
    detail = invoice_from_visit(
        store, actor=CREATOR, visit_id=visit_id, discount="5.50", tax_rate_bps=1000
    )
    invoice = detail["invoice"]
    # Subtotal 125.50, discount 5.50, tax 10% of 120.00 = 12.00.
    assert invoice["subtotal"] == "125.50"
    assert invoice["tax"] == "12.00"
    assert invoice["total"] == "132.00"
    assert invoice["balance"] == "132.00"
    assert len(detail["lines"]) == 2
    invoice_id = int(invoice["id"])
    with pytest.raises(InvalidStateError, match="segregation"):
        issue_invoice(store, actor=CREATOR, invoice_id=invoice_id)
    issued = issue_invoice(store, actor=ISSUER, invoice_id=invoice_id)
    assert issued["status"] == "issued"
    with pytest.raises(InvalidStateError, match="segregation"):
        record_payment(store, actor=ISSUER, invoice_id=invoice_id, amount="10.00", method="card")
    with pytest.raises(ValidationError, match="exceeds"):
        record_payment(store, actor=CASHIER, invoice_id=invoice_id, amount="200.00", method="card")
    partial = record_payment(
        store,
        actor=CASHIER,
        invoice_id=invoice_id,
        amount="32.00",
        method="card",
        reference="txn-1",
        paid_at="2026-01-05T11:00:00Z",
    )
    assert partial["status"] == "partially_paid"
    assert partial["balance"] == "100.00"
    with pytest.raises(ConflictError, match="reference"):
        record_payment(
            store,
            actor=CASHIER,
            invoice_id=invoice_id,
            amount="1.00",
            method="card",
            reference="txn-1",
        )
    paid = record_payment(
        store, actor=CASHIER, invoice_id=invoice_id, amount="100.00", method="transfer"
    )
    assert paid["status"] == "paid"
    assert paid["balance_cents"] == 0
    with pytest.raises(InvalidStateError, match="issued"):
        record_payment(store, actor=CASHIER, invoice_id=invoice_id, amount="1.00", method="cash")
    assert [row["id"] for row in list_invoices(store, status="paid")] == [invoice_id]
    assert len(invoice_detail(store, invoice_id)["payments"]) == 2


def test_manual_invoice_lines_and_void(store: Store, clinic: dict[str, int]) -> None:
    invoice = create_invoice(store, actor=CREATOR, owner_id=clinic["owner_id"])
    invoice_id = int(invoice["id"])
    with pytest.raises(InvalidStateError, match="no chargeable"):
        issue_invoice(store, actor=ISSUER, invoice_id=invoice_id)
    line = add_invoice_line(
        store,
        actor=CREATOR,
        invoice_id=invoice_id,
        description="nail trim",
        quantity=2,
        unit_price="7.25",
    )
    assert line["line_total_cents"] == 1450
    voided = void_invoice(store, actor=ISSUER, invoice_id=invoice_id, reason="entered twice")
    assert voided["status"] == "void"
    with pytest.raises(InvalidStateError, match="only drafts"):
        add_invoice_line(
            store, actor=CREATOR, invoice_id=invoice_id, description="x", unit_price="1.00"
        )


def test_unpriced_treatment_refuses_invoice(store: Store, clinic: dict[str, int]) -> None:
    visit = open_visit_for(store, clinic, "check")
    treatment = add_treatment(
        store, actor=CREATOR, visit_id=int(visit["id"]), kind="other", description="advice"
    )
    complete_treatment(store, clinic, int(treatment["id"]))
    with pytest.raises(InvalidStateError, match="without a price code"):
        invoice_from_visit(store, actor=CREATOR, visit_id=int(visit["id"]))


def test_price_list_rules(store: Store, clinic: dict[str, int]) -> None:
    item = create_price_item(
        store, actor=ACTOR, code="dental", name="Dental scale", unit_price="120.00"
    )
    assert item["code"] == "DENTAL"
    assert item["unit_price"] == "120.00"
    with pytest.raises(ConflictError):
        create_price_item(store, actor=ACTOR, code="DENTAL", name="again", unit_price="1.00")
    with pytest.raises(ValidationError, match="fractional|decimal"):
        create_price_item(store, actor=ACTOR, code="X", name="x", unit_price="1.005")
    deactivate_price_item(store, actor=ACTOR, code="DENTAL")
    assert list_price_items(store, active_only=True) == []
    invoice = create_invoice(store, actor=CREATOR, owner_id=clinic["owner_id"])
    with pytest.raises(InvalidStateError, match="inactive"):
        add_invoice_line(store, actor=CREATOR, invoice_id=int(invoice["id"]), price_code="DENTAL")


def test_invoice_source_must_be_exactly_one(store: Store, clinic: dict[str, int]) -> None:
    with pytest.raises(ValidationError, match="exactly one"):
        create_invoice(store, actor=CREATOR)
    with pytest.raises(ValidationError, match="exactly one"):
        create_invoice(store, actor=CREATOR, owner_id=1, visit_id=1)


def test_invoice_status_derives_from_ledger_not_stored_column(
    store: Store, clinic: dict[str, int]
) -> None:
    invoice = create_invoice(store, actor=CREATOR, owner_id=clinic["owner_id"])
    invoice_id = int(invoice["id"])
    add_invoice_line(
        store, actor=CREATOR, invoice_id=invoice_id, description="Consult", unit_price="40.00"
    )
    issue_invoice(store, actor=ISSUER, invoice_id=invoice_id)
    # The stored column is only the draft/issued/void gate: corrupting
    # it within the issued family cannot rewrite the derived status.
    store.connection.execute("UPDATE invoices SET status = 'paid' WHERE id = ?", (invoice_id,))
    assert list_invoices(store, status="issued")[0]["id"] == invoice_id
    assert list_invoices(store, status="paid") == []
    record_payment(store, actor=CASHIER, invoice_id=invoice_id, amount="40.00", method="card")
    assert list_invoices(store, status="paid")[0]["id"] == invoice_id
    stored = store.connection.execute(
        "SELECT status FROM invoices WHERE id = ?", (invoice_id,)
    ).fetchone()[0]
    assert stored == "paid"  # the raw corruption; no writer maintains it
