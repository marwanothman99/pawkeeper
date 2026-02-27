"""Treatment estimates: consent, acceptance, deposits, conversion."""

from __future__ import annotations

import hashlib
import shlex
from pathlib import Path
from typing import Any

import pytest
from tests.conftest import (
    ACTOR,
    assert_export_only,
    database_at_schema,
    err_cli_as,
    merged,
    ok_json_as,
    quality_findings,
    raw_sql,
    seed_cli_clinic,
    seed_legacy_owner,
    table_names,
)

from vetora.billing import add_invoice_line, get_invoice, issue_invoice
from vetora.branches import create_branch, deactivate_branch
from vetora.death import record_death
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.estimates import create_estimate, get_estimate, list_estimates
from vetora.estimates_consent import record_estimate_consent
from vetora.estimates_conversion import convert_estimate, record_estimate_deposit
from vetora.estimates_lifecycle import (
    accept_estimate,
    decline_estimate,
    revise_estimate,
    send_estimate,
)
from vetora.estimates_lines import (
    add_estimate_line,
    estimate_detail,
    remove_estimate_line,
    update_estimate,
)
from vetora.estimates_reporting import (
    branch_acceptance,
    creator_acceptance,
    estimate_variance,
    expiring_soon,
)
from vetora.health import health_report
from vetora.inventory import create_medicine
from vetora.payments import record_payment
from vetora.prices import create_price_item
from vetora.results_estimates import Estimate
from vetora.store import Store

VALID = "2027-06-30"


def draft(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "title": "Dental surgery",
        "valid_until": VALID,
    }
    return dict(create_estimate(store, **merged(values, overrides)))


def priced(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    """A draft totalling 386.10: 351.00 of lines plus 10% tax."""
    row = draft(store, clinic, tax_rate_bps=1000, **overrides)
    add_estimate_line(
        store,
        actor=ACTOR,
        estimate_id=row["id"],
        description="Anaesthesia",
        quantity=1,
        unit_price="200.00",
    )
    add_estimate_line(
        store,
        actor=ACTOR,
        estimate_id=row["id"],
        description="Extraction",
        quantity=2,
        unit_price="75.50",
    )
    return dict(get_estimate(store, row["id"]))


def sent(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    row = priced(store, clinic, **overrides)
    return dict(send_estimate(store, actor=ACTOR, estimate_id=row["id"]))


def consented(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    row = sent(store, clinic, **overrides)
    record_estimate_consent(
        store,
        actor=ACTOR,
        estimate_id=row["id"],
        accepted_by="Ada Lovelace",
        channel="in_person",
    )
    return row


def accepted(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    row = consented(store, clinic, **overrides)
    return dict(accept_estimate(store, actor=ACTOR, estimate_id=row["id"]))


def expire_raw(store: Store, estimate_id: int) -> None:
    """Backdate an estimate past its validity, as time passing would.

    Creators refuse a past validity and lifecycle stamps refuse the
    future, so an expired sent estimate can only be seeded raw.
    """
    raw_sql(
        store,
        "UPDATE estimates SET created_at = '2025-12-01T09:00:00Z',"
        " sent_at = '2025-12-01T10:00:00Z', valid_until = '2026-01-01'"
        " WHERE id = ?",
        (estimate_id,),
    )


def test_create_lines_and_derived_totals(store: Store, clinic: dict[str, int]) -> None:
    row = priced(store, clinic, deposit_percent_bps=2500)
    assert row["status"] == row["effective_status"] == "draft"
    assert row["owner_id"] == clinic["owner_id"] and row["owner_name"] == "Ada Lovelace"
    assert row["branch_code"] == "MAIN" and row["animal_name"] == "Biscuit"
    assert (row["subtotal"], row["tax"], row["total"]) == ("351.00", "35.10", "386.10")
    # 25% of 386.10 is 96.525, rounded half up to the cent.
    assert row["deposit_due"] == "96.53" and row["deposit_status"] == "unpaid"
    assert row["line_count"] == 2
    assert set(row) == set(Estimate.__annotations__)
    detail = estimate_detail(store, row["id"])
    assert [line["line_total"] for line in detail["lines"]] == ["200.00", "151.00"]
    assert detail["consent"] is None


def test_discount_fixed_deposit_and_price_and_medicine_lines(
    store: Store, clinic: dict[str, int]
) -> None:
    create_price_item(store, actor=ACTOR, code="CONSULT", name="Consultation", unit_price="50.00")
    create_medicine(store, actor=ACTOR, sku="AMOX", name="Amoxicillin", unit="tablets")
    row = draft(store, clinic, discount="10.00", tax_rate_bps=2000, deposit="30.00")
    priced_line = add_estimate_line(
        store, actor=ACTOR, estimate_id=row["id"], price_code="consult", quantity=2
    )
    assert priced_line["price_code"] == "CONSULT"
    assert priced_line["description"] == "Consultation"
    assert priced_line["unit_price"] == "50.00"
    medicine_line = add_estimate_line(
        store,
        actor=ACTOR,
        estimate_id=row["id"],
        medicine_sku="AMOX",
        quantity=14,
        unit_price="0.50",
    )
    assert medicine_line["medicine_sku"] == "AMOX"
    assert medicine_line["description"] == "Amoxicillin"
    estimate = get_estimate(store, row["id"])
    # Subtotal 107.00, less 10.00 discount, plus 20% tax on 97.00.
    assert (estimate["subtotal"], estimate["tax"], estimate["total"]) == (
        "107.00",
        "19.40",
        "116.40",
    )
    assert estimate["deposit_due"] == "30.00"


def test_create_validation(store: Store, clinic: dict[str, int]) -> None:
    with pytest.raises(ValidationError, match="valid until must not be in the past"):
        draft(store, clinic, valid_until="2020-01-01")
    with pytest.raises(ValidationError, match="not both"):
        draft(store, clinic, deposit="10.00", deposit_percent_bps=1000)
    with pytest.raises(ValidationError, match="tax rate basis points"):
        draft(store, clinic, tax_rate_bps=10001)
    with pytest.raises(ValidationError, match="deposit percent basis points"):
        draft(store, clinic, deposit_percent_bps=-1)
    with pytest.raises(ValidationError, match="title must not be blank"):
        draft(store, clinic, title="  ")
    with pytest.raises(NotFoundError, match="animal 999"):
        draft(store, clinic, animal_id=999)
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    deactivate_branch(store, actor=ACTOR, ref="NORTH")
    with pytest.raises(InvalidStateError, match="branch NORTH is inactive"):
        draft(store, clinic, branch="NORTH")


def test_deceased_animal_refused(store: Store, clinic: dict[str, int]) -> None:
    record_death(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        manner="natural",
        died_at="2026-12-01T09:00:00Z",
        recorded_by=clinic["veterinarian_id"],
    )
    with pytest.raises(InvalidStateError, match="deceased"):
        draft(store, clinic)


def test_draft_update_and_line_removal(store: Store, clinic: dict[str, int]) -> None:
    row = priced(store, clinic, deposit="50.00")
    updated = update_estimate(
        store,
        actor=ACTOR,
        estimate_id=row["id"],
        title="Dental surgery (revised)",
        discount="1.00",
        clear_deposit=True,
        notes="Owner prefers mornings",
    )
    assert updated["title"] == "Dental surgery (revised)"
    assert updated["deposit_due_cents"] == 0
    assert updated["deposit_status"] == "none_required"
    assert updated["notes"] == "Owner prefers mornings"
    detail = estimate_detail(store, row["id"])
    removed = remove_estimate_line(
        store, actor=ACTOR, estimate_id=row["id"], line_id=detail["lines"][0]["id"]
    )
    assert [line["description"] for line in removed["lines"]] == ["Extraction"]
    with pytest.raises(NotFoundError, match="has no line"):
        remove_estimate_line(store, actor=ACTOR, estimate_id=row["id"], line_id=999)
    with pytest.raises(ValidationError, match="clear the deposit or set one"):
        update_estimate(
            store, actor=ACTOR, estimate_id=row["id"], deposit="5.00", clear_deposit=True
        )


def test_line_validation(store: Store, clinic: dict[str, int]) -> None:
    row = draft(store, clinic)
    with pytest.raises(ValidationError, match="price code or a medicine sku"):
        add_estimate_line(
            store,
            actor=ACTOR,
            estimate_id=row["id"],
            price_code="X",
            medicine_sku="AMOX",
            unit_price="1.00",
        )
    with pytest.raises(ValidationError, match="description and unit price"):
        add_estimate_line(store, actor=ACTOR, estimate_id=row["id"], description="Only this")
    with pytest.raises(ValidationError, match="quantity must be between"):
        add_estimate_line(
            store,
            actor=ACTOR,
            estimate_id=row["id"],
            description="X",
            unit_price="1.00",
            quantity=0,
        )
    with pytest.raises(NotFoundError, match="medicine NOPE"):
        add_estimate_line(
            store, actor=ACTOR, estimate_id=row["id"], medicine_sku="NOPE", unit_price="1.00"
        )


def test_send_guards_and_immutability(store: Store, clinic: dict[str, int]) -> None:
    empty = draft(store, clinic)
    with pytest.raises(InvalidStateError, match="no lines"):
        send_estimate(store, actor=ACTOR, estimate_id=empty["id"])
    over_discounted = priced(store, clinic, discount="400.00")
    with pytest.raises(ValidationError, match="discount must not exceed"):
        send_estimate(store, actor=ACTOR, estimate_id=over_discounted["id"])
    over_deposit = priced(store, clinic, deposit="999.00")
    with pytest.raises(ValidationError, match="deposit due must not exceed"):
        send_estimate(store, actor=ACTOR, estimate_id=over_deposit["id"])
    row = sent(store, clinic)
    assert row["status"] == "sent" and row["sent_at"] is not None
    with pytest.raises(InvalidStateError, match="only drafts can change"):
        add_estimate_line(
            store, actor=ACTOR, estimate_id=row["id"], description="Late", unit_price="1.00"
        )
    with pytest.raises(InvalidStateError, match="only drafts can change"):
        update_estimate(store, actor=ACTOR, estimate_id=row["id"], title="Changed")
    with pytest.raises(InvalidStateError, match="cannot become sent"):
        send_estimate(store, actor=ACTOR, estimate_id=row["id"])


def test_consent_recording(store: Store, clinic: dict[str, int]) -> None:
    row = sent(store, clinic)
    consent = record_estimate_consent(
        store,
        actor=ACTOR,
        estimate_id=row["id"],
        accepted_by="Ada Lovelace",
        channel="portal",
        notes="Signed in the portal",
    )
    assert consent["consent_text_version"] == "estimate-consent-v1"
    assert "386.10" in consent["consent_text"]
    assert (
        consent["consent_hash"]
        == hashlib.sha256(consent["consent_text"].encode("utf-8")).hexdigest()
    )
    with pytest.raises(InvalidStateError, match="already has a recorded consent"):
        record_estimate_consent(
            store, actor=ACTOR, estimate_id=row["id"], accepted_by="Ada", channel="phone"
        )
    custom = sent(store, clinic)
    recorded = record_estimate_consent(
        store,
        actor=ACTOR,
        estimate_id=custom["id"],
        accepted_by="Ada",
        channel="email",
        consent_text="I agree to the dental estimate.",
    )
    assert recorded["consent_text_version"] == "custom"
    draft_row = priced(store, clinic)
    with pytest.raises(InvalidStateError, match="consent is recorded against a sent"):
        record_estimate_consent(
            store, actor=ACTOR, estimate_id=draft_row["id"], accepted_by="Ada", channel="phone"
        )
    with pytest.raises(ValidationError, match="channel must be one of"):
        record_estimate_consent(
            store, actor=ACTOR, estimate_id=custom["id"], accepted_by="Ada", channel="fax"
        )


def test_accept_requires_consent_and_validity(store: Store, clinic: dict[str, int]) -> None:
    row = sent(store, clinic)
    with pytest.raises(InvalidStateError, match="no recorded client consent"):
        accept_estimate(store, actor=ACTOR, estimate_id=row["id"])
    record_estimate_consent(
        store, actor=ACTOR, estimate_id=row["id"], accepted_by="Ada", channel="phone"
    )
    expire_raw(store, row["id"])
    with pytest.raises(InvalidStateError, match="expired on"):
        accept_estimate(store, actor=ACTOR, estimate_id=row["id"])
    raw_sql(store, "UPDATE estimates SET valid_until = ? WHERE id = ?", (VALID, row["id"]))
    done = accept_estimate(store, actor=ACTOR, estimate_id=row["id"])
    assert done["status"] == "accepted" and done["decided_at"] is not None
    with pytest.raises(InvalidStateError, match="final"):
        decline_estimate(store, actor=ACTOR, estimate_id=row["id"], reason="changed mind")


def test_consent_after_validity_refused(store: Store, clinic: dict[str, int]) -> None:
    row = sent(store, clinic)
    expire_raw(store, row["id"])
    with pytest.raises(InvalidStateError, match="consent after validity"):
        record_estimate_consent(
            store, actor=ACTOR, estimate_id=row["id"], accepted_by="Ada", channel="phone"
        )


def test_decline_requires_reason_and_no_consent(store: Store, clinic: dict[str, int]) -> None:
    row = sent(store, clinic)
    with pytest.raises(ValidationError, match="reason must not be blank"):
        decline_estimate(store, actor=ACTOR, estimate_id=row["id"], reason=" ")
    declined = decline_estimate(
        store, actor=ACTOR, estimate_id=row["id"], reason="Too expensive this month"
    )
    assert declined["status"] == "declined"
    assert declined["decline_reason"] == "Too expensive this month"
    consented_row = consented(store, clinic)
    with pytest.raises(InvalidStateError, match="already has a recorded consent"):
        decline_estimate(store, actor=ACTOR, estimate_id=consented_row["id"], reason="no")


def test_revise_supersedes_and_copies_lines(store: Store, clinic: dict[str, int]) -> None:
    row = sent(store, clinic, deposit_percent_bps=2500)
    revision = revise_estimate(
        store,
        actor="vet",
        estimate_id=row["id"],
        title="Dental surgery v2",
        valid_until="2027-07-31",
    )
    assert revision["status"] == "draft" and revision["total"] == "386.10"
    assert revision["line_count"] == 2 and revision["created_by"] == "vet"
    old = get_estimate(store, row["id"])
    assert old["status"] == "superseded" and old["superseded_by_id"] == revision["id"]
    # The revision is a draft again: lines can change before re-sending.
    add_estimate_line(
        store, actor=ACTOR, estimate_id=revision["id"], description="Polish", unit_price="20.00"
    )
    assert get_estimate(store, revision["id"])["subtotal"] == "371.00"
    done = accepted(store, clinic)
    with pytest.raises(InvalidStateError, match="cannot become superseded"):
        revise_estimate(store, actor=ACTOR, estimate_id=done["id"])


def test_revise_expired_needs_new_validity(store: Store, clinic: dict[str, int]) -> None:
    row = sent(store, clinic)
    expire_raw(store, row["id"])
    assert get_estimate(store, row["id"])["effective_status"] == "expired"
    with pytest.raises(ValidationError, match="not in the past"):
        revise_estimate(store, actor=ACTOR, estimate_id=row["id"])
    revision = revise_estimate(store, actor=ACTOR, estimate_id=row["id"], valid_until=VALID)
    assert revision["status"] == "draft"


def test_deposit_recording(store: Store, clinic: dict[str, int]) -> None:
    row = sent(store, clinic, deposit="100.00")
    partial = record_estimate_deposit(
        store,
        actor="cashier",
        estimate_id=row["id"],
        amount="40.00",
        method="card",
        reference="txn-1",
    )
    assert partial["deposit_status"] == "partially_paid"
    assert partial["deposit_balance"] == "60.00"
    with pytest.raises(ValidationError, match="exceeds the deposit balance"):
        record_estimate_deposit(
            store, actor="cashier", estimate_id=row["id"], amount="60.01", method="cash"
        )
    full = record_estimate_deposit(
        store, actor="cashier", estimate_id=row["id"], amount="60.00", method="cash"
    )
    assert full["deposit_status"] == "paid" and full["deposit_paid"] == "100.00"
    with pytest.raises(InvalidStateError, match="cannot be superseded"):
        revise_estimate(store, actor=ACTOR, estimate_id=row["id"])
    no_deposit = sent(store, clinic)
    with pytest.raises(InvalidStateError, match="requires no deposit"):
        record_estimate_deposit(
            store, actor="cashier", estimate_id=no_deposit["id"], amount="1.00", method="cash"
        )
    draft_row = priced(store, clinic, deposit="10.00")
    with pytest.raises(InvalidStateError, match="deposits are taken on sent"):
        record_estimate_deposit(
            store, actor="cashier", estimate_id=draft_row["id"], amount="1.00", method="cash"
        )
    with pytest.raises(ValidationError, match="method must be one of"):
        record_estimate_deposit(
            store, actor="cashier", estimate_id=row["id"], amount="1.00", method="cheque"
        )


def test_convert_to_invoice_and_variance(store: Store, clinic: dict[str, int]) -> None:
    row = accepted(store, clinic, deposit="100.00")
    record_estimate_deposit(
        store, actor="cashier", estimate_id=row["id"], amount="100.00", method="card"
    )
    result = convert_estimate(store, actor=ACTOR, estimate_id=row["id"])
    invoice = get_invoice(store, result["invoice_id"])
    assert invoice["status"] == "draft"
    assert invoice["owner_id"] == clinic["owner_id"]
    assert invoice["total"] == "386.10" and invoice["tax_rate_bps"] == 1000
    assert result["estimate"]["converted_invoice_id"] == invoice["id"]
    with pytest.raises(InvalidStateError, match="already converted"):
        convert_estimate(store, actor=ACTOR, estimate_id=row["id"])
    # Actuals drift: an extra line, then issue and part-pay.
    add_invoice_line(
        store,
        actor=ACTOR,
        invoice_id=invoice["id"],
        description="Extra extraction",
        unit_price="50.00",
    )
    issue_invoice(store, actor="manager", invoice_id=invoice["id"])
    record_payment(store, actor="cashier", invoice_id=invoice["id"], amount="100.00", method="card")
    variance = estimate_variance(store)
    assert len(variance) == 1
    entry = variance[0]
    assert entry["total"] == "386.10"
    assert entry["invoiced_total"] == "441.10"
    assert entry["variance"] == "55.00"
    assert entry["variance_percent"] == 14.25
    assert entry["deposit_paid"] == "100.00"
    assert entry["invoice_status"] == "partially_paid"
    unconverted = sent(store, clinic)
    with pytest.raises(InvalidStateError, match="only an accepted estimate converts"):
        convert_estimate(store, actor=ACTOR, estimate_id=unconverted["id"])


def test_list_filters_and_expiring(store: Store, clinic: dict[str, int]) -> None:
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    north = sent(store, clinic, branch="NORTH", valid_until="2027-01-10")
    sent(store, clinic, valid_until="2027-03-01")
    draft(store, clinic)
    assert len(list_estimates(store)) == 3
    assert [row["id"] for row in list_estimates(store, branch="NORTH")] == [north["id"]]
    assert len(list_estimates(store, status="sent")) == 2
    assert len(list_estimates(store, status="draft")) == 1
    assert len(list_estimates(store, owner_id=clinic["owner_id"])) == 3
    assert len(list_estimates(store, created_by=ACTOR)) == 3
    assert list_estimates(store, created_by="nobody") == []
    soon = expiring_soon(store, as_of="2027-01-01", within_days=14)
    assert [row["id"] for row in soon] == [north["id"]]
    assert soon[0]["days_remaining"] == 9
    assert expiring_soon(store, as_of="2027-01-01", within_days=14, branch="MAIN") == []
    with pytest.raises(ValidationError, match="within days"):
        expiring_soon(store, within_days=400)


def test_acceptance_summaries_with_zero_rows(store: Store, clinic: dict[str, int]) -> None:
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    accepted(store, clinic)
    declined_row = sent(store, clinic)
    decline_estimate(store, actor=ACTOR, estimate_id=declined_row["id"], reason="cost")
    draft(store, clinic)
    branches = {row["branch_code"]: row for row in branch_acceptance(store)}
    assert branches["MAIN"]["estimates"] == 3
    assert branches["MAIN"]["accepted"] == 1 and branches["MAIN"]["declined"] == 1
    assert branches["MAIN"]["decided"] == 2
    assert branches["MAIN"]["acceptance_rate_percent"] == 50.0
    assert branches["MAIN"]["accepted_total"] == "386.10"
    assert branches["NORTH"]["estimates"] == 0
    assert branches["NORTH"]["acceptance_rate_percent"] is None
    creators = creator_acceptance(store)
    assert [row["created_by"] for row in creators] == [ACTOR]
    assert creators[0]["acceptance_rate_percent"] == 50.0
    # A period before any estimate existed still lists every creator.
    past = creator_acceptance(store, from_date="2020-01-01", to_date="2020-01-31")
    assert past[0]["estimates"] == 0 and past[0]["acceptance_rate_percent"] is None


def test_quality_checks(store: Store, clinic: dict[str, int]) -> None:
    row = sent(store, clinic, deposit="10.00")
    # Corruption the domain refuses, written raw for the checks to name.
    expire_raw(store, row["id"])
    findings = quality_findings(store, "estimate_sent_expired")
    assert [finding["entity_id"] for finding in findings] == [row["id"]]
    raw_sql(
        store,
        "UPDATE estimates SET status = 'accepted', decided_at = '2026-01-02T09:00:00Z',"
        " deposit_paid_cents = 99999, deposit_method = 'cash',"
        " deposit_paid_at = '2026-01-02T09:00:00Z', discount_cents = 99999 WHERE id = ?",
        (row["id"],),
    )
    for code in (
        "estimate_accepted_without_consent",
        "estimate_accepted_not_converted",
        "estimate_deposit_overpaid",
        "estimate_discount_exceeds_subtotal",
    ):
        findings = quality_findings(store, code)
        assert [finding["entity_id"] for finding in findings] == [row["id"]], code
        assert findings[0]["branch_code"] == "MAIN"


def test_branch_deactivation_blocked_by_open_estimate(store: Store, clinic: dict[str, int]) -> None:
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    row = sent(store, clinic, branch="NORTH")
    with pytest.raises(InvalidStateError, match="open estimate"):
        deactivate_branch(store, actor=ACTOR, ref="NORTH")
    decline_estimate(store, actor=ACTOR, estimate_id=row["id"], reason="moved")
    assert deactivate_branch(store, actor=ACTOR, ref="NORTH")["status"] == "inactive"


def test_export_health_and_migration_39(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    accepted(store, clinic)
    assert store.schema_version == 39
    health = health_report(store)
    assert health["status"] == "ok"
    assert health["counts"]["estimates"] == 1
    assert health["counts"]["estimate_lines"] == 2
    assert health["counts"]["estimate_consents"] == 1
    # Lines export two rows, so only the one-row entities use the helper.
    assert_export_only(store, tmp_path, ("estimates", "estimate_consents"))
    path = tmp_path / "old.db"
    seed_legacy_owner(database_at_schema(path, 38))
    with Store(path) as upgraded:
        assert upgraded.schema_version == 39
        assert {"estimates", "estimate_lines", "estimate_consents"} <= table_names(upgraded)


def test_estimate_flow_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    seed_cli_clinic(db)

    def run(command: str) -> Any:
        return ok_json_as(db, ACTOR, capsys, *shlex.split(command))

    row = run(
        "estimate create --animal-id 1 --title 'Dental surgery'"
        " --valid-until 2027-06-30 --tax-rate-bps 1000 --deposit-percent-bps 2500"
    )
    assert row["id"] == 1 and row["status"] == "draft"
    run("estimate add-line 1 --description Anaesthesia --unit-price 200.00")
    run("estimate add-line 1 --description Extraction --quantity 2 --unit-price 75.50")
    assert run("estimate show 1")["estimate"]["total"] == "386.10"
    assert run("estimate send 1")["status"] == "sent"
    consent = run("estimate consent 1 --accepted-by Ada --channel in_person")
    assert consent["consent_text_version"] == "estimate-consent-v1"
    assert run("estimate accept 1")["status"] == "accepted"
    deposit = run("estimate deposit 1 --amount 96.53 --method card --reference txn-9")
    assert deposit["deposit_status"] == "paid"
    converted = run("estimate convert 1")
    assert converted["invoice_id"] == 1
    assert run("invoice show 1")["invoice"]["total"] == "386.10"
    assert run("estimate variance")[0]["variance"] == "0.00"
    assert run("estimate branch-summary")[0]["acceptance_rate_percent"] == 100.0
    assert run("estimate creator-summary")[0]["created_by"] == ACTOR
    assert len(run("estimate list --status accepted")) == 1
    code, err = err_cli_as(db, ACTOR, capsys, "estimate", "accept", "1")
    assert code == 1 and "final" in err
    code, err = err_cli_as(
        db,
        ACTOR,
        capsys,
        "estimate",
        "create",
        "--animal-id",
        "1",
        "--title",
        "X",
        "--valid-until",
        "2020-01-01",
    )
    assert code == 2 and "past" in err
