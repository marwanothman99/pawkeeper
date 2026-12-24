"""Treatment estimates: consent, acceptance, deposits, conversion."""

from __future__ import annotations

import hashlib
import shlex
import sys
from pathlib import Path
from typing import Any

import pytest

from pawkeeper.billing import add_invoice_line, get_invoice, issue_invoice
from pawkeeper.branches import create_branch, deactivate_branch
from pawkeeper.death import record_death
from pawkeeper.errors import InvalidStateError, NotFoundError, ValidationError
from pawkeeper.estimates import create_estimate, get_estimate, list_estimates
from pawkeeper.estimates_consent import record_estimate_consent
from pawkeeper.estimates_conversion import convert_estimate, record_estimate_deposit
from pawkeeper.estimates_document import estimate_document
from pawkeeper.estimates_lifecycle import (
    accept_estimate,
    decline_estimate,
    revise_estimate,
    send_estimate,
)
from pawkeeper.estimates_lines import (
    add_estimate_line,
    estimate_detail,
    remove_estimate_line,
    update_estimate,
)
from pawkeeper.estimates_reporting import (
    branch_acceptance,
    creator_acceptance,
    estimate_pipeline,
    estimate_variance,
    expiring_soon,
)
from pawkeeper.health import health_report
from pawkeeper.inventory import create_medicine
from pawkeeper.payments import record_payment
from pawkeeper.prices import create_price_item
from pawkeeper.results_estimates import Estimate
from pawkeeper.store import Store
from tests.conftest import (
    ACTOR,
    actor_values,
    assert_export_only,
    database_at_schema,
    err_cli_as,
    merged,
    ok_json_as,
    quality_findings,
    raw_sql,
    seed_legacy_owner,
    seeded_cli_db,
    table_names,
)

VALID = "2027-06-30"


def draft(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    values = actor_values(
        animal_id=clinic["animal_id"],
        title="Dental surgery",
        valid_until=VALID,
    )
    return dict(create_estimate(store, **merged(values, overrides)))


def priced(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    """A draft totalling 386.10: 351.00 of lines plus 10% tax."""
    row = draft(store, clinic, tax_rate_bps=1000, **overrides)
    add_line(store, row["id"], description="Anaesthesia", unit_price="200.00")
    add_line(store, row["id"], description="Extraction", quantity=2, unit_price="75.50")
    return dict(get_estimate(store, row["id"]))


def sent(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    row = priced(store, clinic, **overrides)
    return dict(send_estimate(store, actor=ACTOR, estimate_id=row["id"]))


def consented(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    row = sent(store, clinic, **overrides)
    consent(store, row["id"], accepted_by="Ada Lovelace", channel="in_person")
    return row


def accepted(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    row = consented(store, clinic, **overrides)
    return dict(accept_estimate(store, actor=ACTOR, estimate_id=row["id"]))


def consent(store: Store, estimate_id: int, **overrides: Any) -> dict[str, Any]:
    values = actor_values(
        estimate_id=estimate_id,
        accepted_by="Ada",
        channel="phone",
    )
    return dict(record_estimate_consent(store, **merged(values, overrides)))


def deposit(store: Store, estimate_id: int, amount: str, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": "cashier",
        "estimate_id": estimate_id,
        "amount": amount,
        "method": "cash",
    }
    return dict(record_estimate_deposit(store, **merged(values, overrides)))


def decline(store: Store, estimate_id: int, reason: str = "cost", **overrides: Any) -> Any:
    values: dict[str, Any] = {"actor": ACTOR, "estimate_id": estimate_id, "reason": reason}
    return decline_estimate(store, **merged(values, overrides))


def add_line(store: Store, estimate_id: int, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {"actor": ACTOR, "estimate_id": estimate_id}
    return dict(add_estimate_line(store, **merged(values, overrides)))


def north_branch(store: Store) -> None:
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")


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
    priced_line = add_line(store, row["id"], price_code="consult", quantity=2)
    assert priced_line["price_code"] == "CONSULT"
    assert priced_line["description"] == "Consultation"
    assert priced_line["unit_price"] == "50.00"
    medicine_line = add_line(store, row["id"], medicine_sku="AMOX", quantity=14, unit_price="0.50")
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
    north_branch(store)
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
        add_line(
            store,
            row["id"],
            price_code="X",
            medicine_sku="AMOX",
            unit_price="1.00",
        )
    with pytest.raises(ValidationError, match="description and unit price"):
        add_line(store, row["id"], description="Only this")
    with pytest.raises(ValidationError, match="quantity must be between"):
        add_line(
            store,
            row["id"],
            description="X",
            unit_price="1.00",
            quantity=0,
        )
    with pytest.raises(NotFoundError, match="medicine NOPE"):
        add_line(store, row["id"], medicine_sku="NOPE", unit_price="1.00")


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
        add_line(store, row["id"], description="Late", unit_price="1.00")
    with pytest.raises(InvalidStateError, match="only drafts can change"):
        update_estimate(store, actor=ACTOR, estimate_id=row["id"], title="Changed")
    with pytest.raises(InvalidStateError, match="cannot become sent"):
        send_estimate(store, actor=ACTOR, estimate_id=row["id"])


def test_consent_recording(store: Store, clinic: dict[str, int]) -> None:
    row = sent(store, clinic)
    recorded_consent = consent(
        store, row["id"], accepted_by="Ada Lovelace", channel="portal", notes="Signed in the portal"
    )
    assert recorded_consent["consent_text_version"] == "estimate-consent-v1"
    assert "386.10" in recorded_consent["consent_text"]
    digest = hashlib.sha256(recorded_consent["consent_text"].encode("utf-8")).hexdigest()
    assert recorded_consent["consent_hash"] == digest
    with pytest.raises(InvalidStateError, match="already has a recorded consent"):
        consent(store, row["id"])
    custom = sent(store, clinic)
    recorded = consent(
        store, custom["id"], channel="email", consent_text="I agree to the dental estimate."
    )
    assert recorded["consent_text_version"] == "custom"
    draft_row = priced(store, clinic)
    with pytest.raises(InvalidStateError, match="consent is recorded against a sent"):
        consent(store, draft_row["id"])
    with pytest.raises(ValidationError, match="channel must be one of"):
        consent(store, custom["id"], channel="fax")


def test_accept_requires_consent_and_validity(store: Store, clinic: dict[str, int]) -> None:
    row = sent(store, clinic)
    with pytest.raises(InvalidStateError, match="no recorded client consent"):
        accept_estimate(store, actor=ACTOR, estimate_id=row["id"])
    consent(store, row["id"])
    expire_raw(store, row["id"])
    with pytest.raises(InvalidStateError, match="expired on"):
        accept_estimate(store, actor=ACTOR, estimate_id=row["id"])
    raw_sql(store, "UPDATE estimates SET valid_until = ? WHERE id = ?", (VALID, row["id"]))
    done = accept_estimate(store, actor=ACTOR, estimate_id=row["id"])
    assert done["status"] == "accepted" and done["decided_at"] is not None
    with pytest.raises(InvalidStateError, match="final"):
        decline(store, row["id"], "changed mind")


def test_consent_after_validity_refused(store: Store, clinic: dict[str, int]) -> None:
    row = sent(store, clinic)
    expire_raw(store, row["id"])
    with pytest.raises(InvalidStateError, match="consent after validity"):
        consent(store, row["id"])


def test_decline_requires_reason_and_no_consent(store: Store, clinic: dict[str, int]) -> None:
    row = sent(store, clinic)
    with pytest.raises(ValidationError, match="reason must not be blank"):
        decline(store, row["id"], " ")
    declined = decline(store, row["id"], "Too expensive this month")
    assert declined["status"] == "declined"
    assert declined["decline_reason"] == "Too expensive this month"
    consented_row = consented(store, clinic)
    with pytest.raises(InvalidStateError, match="already has a recorded consent"):
        decline(store, consented_row["id"], "no")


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
    add_line(store, revision["id"], description="Polish", unit_price="20.00")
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
    partial = deposit(store, row["id"], "40.00", method="card", reference="txn-1")
    assert partial["deposit_status"] == "partially_paid"
    assert partial["deposit_balance"] == "60.00"
    with pytest.raises(ValidationError, match="exceeds the deposit balance"):
        deposit(store, row["id"], "60.01", method="cash")
    full = deposit(store, row["id"], "60.00", method="cash")
    assert full["deposit_status"] == "paid" and full["deposit_paid"] == "100.00"
    with pytest.raises(InvalidStateError, match="cannot be superseded"):
        revise_estimate(store, actor=ACTOR, estimate_id=row["id"])
    no_deposit = sent(store, clinic)
    with pytest.raises(InvalidStateError, match="requires no deposit"):
        deposit(store, no_deposit["id"], "1.00", method="cash")
    draft_row = priced(store, clinic, deposit="10.00")
    with pytest.raises(InvalidStateError, match="deposits are taken on sent"):
        deposit(store, draft_row["id"], "1.00", method="cash")
    with pytest.raises(ValidationError, match="method must be one of"):
        deposit(store, row["id"], "1.00", method="cheque")


def test_convert_to_invoice_and_variance(store: Store, clinic: dict[str, int]) -> None:
    row = accepted(store, clinic, deposit="100.00")
    deposit(store, row["id"], "100.00", method="card")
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
    north_branch(store)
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
    north_branch(store)
    accepted(store, clinic)
    declined_row = sent(store, clinic)
    decline(store, declined_row["id"], "cost")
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
    north_branch(store)
    row = sent(store, clinic, branch="NORTH")
    with pytest.raises(InvalidStateError, match="open estimate"):
        deactivate_branch(store, actor=ACTOR, ref="NORTH")
    decline(store, row["id"], "moved")
    assert deactivate_branch(store, actor=ACTOR, ref="NORTH")["status"] == "inactive"


def test_export_health_and_migration_39(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    accepted(store, clinic)
    assert store.schema_version == 46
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
        assert upgraded.schema_version == 46
        assert {"estimates", "estimate_lines", "estimate_consents"} <= table_names(upgraded)


@pytest.mark.skipif(sys.platform == "win32", reason="shlex.split corrupts Windows paths")
def test_estimate_flow_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = seeded_cli_db(tmp_path)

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
    assert "Total: 386.10" in run("estimate document 1")["document"]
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
    assert run("estimate pipeline")[3]["effective_status"] == "accepted"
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


def test_document_renders_client_copy(store: Store, clinic: dict[str, int]) -> None:
    row = accepted(store, clinic, deposit_percent_bps=2500)
    deposit(store, row["id"], "96.53", method="card", reference="txn-9")
    convert_estimate(store, actor=ACTOR, estimate_id=row["id"])
    rendered = estimate_document(store, row["id"])
    assert set(rendered) == {"estimate_id", "document"}
    text = rendered["document"]
    assert text.startswith(f"ESTIMATE {row['id']} - Dental surgery\n")
    assert "1 x Anaesthesia [-] @ 200.00 = 200.00" in text
    assert "2 x Extraction [-] @ 75.50 = 151.00" in text
    assert "Subtotal: 351.00" in text and "Tax (1000 bps): 35.10" in text
    assert "Total: 386.10" in text
    assert "Deposit due: 96.53  Paid: 96.53  Balance: 0.00 (paid)" in text
    assert "via card ref txn-9" in text
    assert "Client consent: Ada Lovelace via in_person" in text
    assert "estimate-consent-v1, sha256 " in text
    assert "Converted to invoice: 1 at " in text
    assert estimate_document(store, row["id"]) == rendered
    bare = draft(store, clinic, title="Checkup")
    bare_text = estimate_document(store, bare["id"])["document"]
    assert "(no lines yet)" in bare_text
    assert "Client consent: not recorded" in bare_text
    assert "Deposit due: 0.00" in bare_text and "(none_required)" in bare_text
    gone = sent(store, clinic)
    decline(store, gone["id"], "too dear")
    assert "Declined: too dear" in estimate_document(store, gone["id"])["document"]
    old = sent(store, clinic)
    revised = revise_estimate(store, actor=ACTOR, estimate_id=old["id"])
    assert (
        f"Superseded by estimate: {revised['id']}"
        in estimate_document(store, old["id"])["document"]
    )
    with pytest.raises(NotFoundError):
        estimate_document(store, 9999)


def test_pipeline_counts_by_effective_status(store: Store, clinic: dict[str, int]) -> None:
    empty = estimate_pipeline(store)
    assert [row["effective_status"] for row in empty] == [
        "draft",
        "sent",
        "expired",
        "accepted",
        "declined",
        "superseded",
    ]
    assert all(row["estimates"] == 0 and row["estimated_total"] == "0.00" for row in empty)
    assert all(row["oldest_created_at"] is None for row in empty)
    priced(store, clinic)
    live = sent(store, clinic, deposit_percent_bps=2500)
    stale = sent(store, clinic)
    expire_raw(store, stale["id"])
    done = accepted(store, clinic, deposit_percent_bps=2500)
    deposit(store, done["id"], "96.53")
    convert_estimate(store, actor=ACTOR, estimate_id=done["id"])
    refused = sent(store, clinic)
    decline(store, refused["id"], "cost")
    revise_estimate(store, actor=ACTOR, estimate_id=live["id"])
    rows = {row["effective_status"]: row for row in estimate_pipeline(store)}
    assert rows["draft"]["estimates"] == 2  # the priced draft and the revision
    assert rows["sent"]["estimates"] == 0
    assert rows["expired"]["estimates"] == 1
    assert rows["accepted"]["estimates"] == 1 and rows["accepted"]["converted"] == 1
    assert rows["accepted"]["estimated_total"] == "386.10"
    assert rows["accepted"]["deposit_paid"] == "96.53"
    assert rows["accepted"]["deposit_balance"] == "0.00"
    assert rows["declined"]["estimates"] == 1
    assert rows["superseded"]["estimates"] == 1
    assert rows["superseded"]["deposit_due"] == "96.53"
    assert rows["draft"]["oldest_created_at"] is not None
    north_branch(store)
    north = estimate_pipeline(store, branch="NORTH")
    assert all(row["estimates"] == 0 for row in north)
    with pytest.raises(NotFoundError):
        estimate_pipeline(store, branch="NOWHERE")
