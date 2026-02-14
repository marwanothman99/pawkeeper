"""Pharmacy dispensing: prescriptions, fills, labels, refills, reporting."""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

import pytest
from tests.conftest import (
    ACTOR,
    assert_export_only,
    create_inactive_veterinarian,
    create_second_animal,
    database_at_schema,
    err_cli_as,
    ok_json_as,
    quality_findings,
    raw_sql,
    seed_cli_clinic,
    seed_legacy_owner,
    table_names,
)

from vetora.branches import create_branch, deactivate_branch
from vetora.chronic import create_condition
from vetora.chronic_adherence import log_adherence
from vetora.chronic_medication import change_schedule_status, create_schedule
from vetora.death import record_death
from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from vetora.health import health_report
from vetora.inventory import create_medicine, get_medicine
from vetora.pharmacy import cancel_prescription, create_prescription, list_prescriptions
from vetora.pharmacy_dispensing import (
    dispense_prescription,
    dispensing_label,
    get_dispensing_event,
    list_dispensing_events,
)
from vetora.pharmacy_refills import (
    decide_refill_request,
    get_refill_request,
    list_refill_requests,
    request_refill,
)
from vetora.pharmacy_reporting import (
    branch_summary,
    medicine_summary,
    prescriber_summary,
    prescription_detail,
    refill_due,
)
from vetora.registry import create_staff
from vetora.results_pharmacy import (
    DispensingEvent,
    PharmacyBranchSummary,
    PharmacyLabel,
    PharmacyMedicineSummary,
    PharmacyPrescriberSummary,
    Prescription,
    RefillDue,
    RefillRequest,
)
from vetora.stock import receive_stock
from vetora.store import Store

ISSUED = "2026-05-01T09:00:00Z"


def seed_medicine(
    store: Store,
    *,
    sku: str = "AMOX",
    controlled: bool = False,
    lots: tuple[tuple[str, str, int], ...] = (("L1", "2027-01-01", 10), ("L2", "2027-06-01", 50)),
) -> dict[str, Any]:
    medicine = create_medicine(
        store,
        actor=ACTOR,
        sku=sku,
        name="Amoxicillin" if sku == "AMOX" else "Ketamine",
        unit="tablets" if sku == "AMOX" else "ml",
        controlled=controlled,
    )
    for lot, expires, quantity in lots:
        receive_stock(
            store,
            actor=ACTOR,
            sku=sku,
            lot=lot,
            expires_on=expires,
            quantity=quantity,
            witness="witness" if controlled else None,
        )
    return dict(medicine)


def prescribe(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "prescriber_id": clinic["veterinarian_id"],
        "sku": "AMOX",
        "dose_instructions": "1 tablet twice daily with food",
        "quantity_prescribed": 14,
        "repeats_authorised": 2,
        "quantity_per_day": 2,
        "issued_at": ISSUED,
        "expires_on": "2027-05-01",
        "warnings": "Give with food",
    }
    values.update(overrides)
    return dict(create_prescription(store, **values))


def dispense(
    store: Store, clinic: dict[str, int], prescription_id: int, **overrides: Any
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "prescription_id": prescription_id,
        "dispensed_by": clinic["nurse_id"],
        "dispensed_at": "2026-05-01T10:00:00Z",
    }
    values.update(overrides)
    return dict(dispense_prescription(store, **values))


def test_prescribe_derived_totals_and_listing(store: Store, clinic: dict[str, int]) -> None:
    seed_medicine(store)
    row = prescribe(store, clinic)
    assert set(row) == set(Prescription.__annotations__)
    assert row["total_authorised"] == 42
    assert row["quantity_dispensed"] == 0 and row["quantity_remaining"] == 42
    assert row["repeats_remaining"] == 2 and row["dispensing_events"] == 0
    assert row["status"] == row["effective_status"] == "active"
    assert row["branch_code"] == "MAIN" and row["controlled"] is False
    assert row["animal_name"] == "Biscuit" and row["owner_name"] == "Ada Lovelace"
    assert [p["id"] for p in list_prescriptions(store, animal_id=clinic["animal_id"])] == [1]
    assert [p["id"] for p in list_prescriptions(store, sku="amox", status="active")] == [1]
    assert list_prescriptions(store, status="expired") == []
    assert list_prescriptions(store, branch="MAIN", prescriber_id=clinic["veterinarian_id"])
    with pytest.raises(NotFoundError, match="prescription 99"):
        prescription_detail(store, 99)
    with pytest.raises(ValidationError, match="status must be one of"):
        list_prescriptions(store, status="pending")


def test_prescribe_validation_and_deceased_guard(store: Store, clinic: dict[str, int]) -> None:
    seed_medicine(store)
    with pytest.raises(ValidationError, match="not a veterinarian"):
        prescribe(store, clinic, prescriber_id=clinic["nurse_id"])
    inactive = create_inactive_veterinarian(store)
    with pytest.raises(InvalidStateError, match="inactive"):
        prescribe(store, clinic, prescriber_id=inactive["id"])
    with pytest.raises(ValidationError, match="expires on must not be before"):
        prescribe(store, clinic, expires_on="2026-04-30")
    with pytest.raises(ValidationError, match="quantity prescribed must be between"):
        prescribe(store, clinic, quantity_prescribed=0)
    with pytest.raises(ValidationError, match="repeats authorised must be between"):
        prescribe(store, clinic, repeats_authorised=13)
    with pytest.raises(ValidationError, match="quantity per day must be between"):
        prescribe(store, clinic, quantity_per_day=0)
    with pytest.raises(ValidationError, match="dose instructions must not be blank"):
        prescribe(store, clinic, dose_instructions="  ")
    with pytest.raises(NotFoundError, match="medicine NOPE"):
        prescribe(store, clinic, sku="NOPE")
    record_death(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        manner="natural",
        died_at="2026-04-01T10:00:00Z",
        recorded_by=clinic["veterinarian_id"],
    )
    with pytest.raises(InvalidStateError, match="deceased"):
        prescribe(store, clinic)


def make_schedule(
    store: Store, clinic: dict[str, int], *, medicine_id: int | None, animal_id: int | None = None
) -> dict[str, Any]:
    condition = create_condition(
        store,
        actor=ACTOR,
        animal_id=animal_id or clinic["animal_id"],
        condition_code="diabetes",
        diagnosed_on="2026-04-01",
        diagnosed_by=clinic["veterinarian_id"],
    )
    return dict(
        create_schedule(
            store,
            actor=ACTOR,
            condition_id=condition["id"],
            drug_name="Amoxicillin",
            dose_text="1 tablet twice daily",
            frequency_per_day=2,
            starts_on="2026-04-01",
            prescribed_by=clinic["veterinarian_id"],
            medicine_id=medicine_id,
        )
    )


def test_schedule_link_guards(store: Store, clinic: dict[str, int]) -> None:
    medicine = seed_medicine(store)
    schedule = make_schedule(store, clinic, medicine_id=medicine["id"])
    row = prescribe(store, clinic, schedule_id=schedule["id"])
    assert row["schedule_id"] == schedule["id"]
    second = create_second_animal(store, clinic)
    other = make_schedule(store, clinic, medicine_id=medicine["id"], animal_id=int(second["id"]))
    with pytest.raises(ValidationError, match="different animal"):
        prescribe(store, clinic, schedule_id=other["id"])
    seed_medicine(store, sku="KET", controlled=True, lots=(("K1", "2027-01-01", 5),))
    with pytest.raises(ValidationError, match="different medicine"):
        prescribe(store, clinic, sku="KET", schedule_id=schedule["id"])
    with pytest.raises(NotFoundError, match="medication schedule 99"):
        prescribe(store, clinic, schedule_id=99)
    change_schedule_status(
        store, actor=ACTOR, schedule_id=schedule["id"], new_status="stopped", on="2026-04-20"
    )
    with pytest.raises(InvalidStateError, match="stopped"):
        prescribe(store, clinic, schedule_id=schedule["id"])


def test_dispense_fefo_label_and_completion(store: Store, clinic: dict[str, int]) -> None:
    seed_medicine(store)
    row = prescribe(store, clinic)
    result = dispense(store, clinic, row["id"])
    event = result["event"]
    assert set(event) == set(DispensingEvent.__annotations__)
    assert [(b["lot"], b["quantity"]) for b in event["batches"]] == [("L1", 10), ("L2", 4)]
    assert get_medicine(store, "AMOX")["quantity_on_hand"] == 46
    assert result["prescription"]["quantity_remaining"] == 28
    assert result["prescription"]["repeats_remaining"] == 1
    label = dispensing_label(store, event["id"])
    assert set(label) == set(PharmacyLabel.__annotations__)
    assert label["label"] == result["label"]
    for fragment in (
        "Animal: Biscuit (dog) - Owner: Ada Lovelace",
        "Medicine: Amoxicillin (AMOX) - 14 tablets",
        "Dose: 1 tablet twice daily with food",
        "Warnings: Give with food",
        "Batches: L1 (expires 2027-01-01, 10), L2 (expires 2027-06-01, 4)",
        "repeats remaining after this fill: 1",
    ):
        assert fragment in label["label"]
    dispense(store, clinic, row["id"], dispensed_at="2026-05-08T10:00:00Z")
    final = dispense(store, clinic, row["id"], dispensed_at="2026-05-15T10:00:00Z")
    assert final["prescription"]["status"] == "completed"
    assert final["prescription"]["quantity_remaining"] == 0
    assert final["prescription"]["status_reason"] == "authorised quantity dispensed"
    # The first label still says what it said when printed.
    assert "repeats remaining after this fill: 1" in dispensing_label(store, event["id"])["label"]
    with pytest.raises(InvalidStateError, match="completed"):
        dispense(store, clinic, row["id"], dispensed_at="2026-05-16T10:00:00Z")
    detail = prescription_detail(store, row["id"])
    assert len(detail["dispensing_events"]) == 3 and detail["refill_requests"] == []
    assert [e["id"] for e in list_dispensing_events(store, prescription_id=row["id"])] == [3, 2, 1]
    assert list_dispensing_events(store, animal_id=clinic["animal_id"], sku="AMOX")
    with pytest.raises(NotFoundError, match="dispensing event 99"):
        get_dispensing_event(store, 99)


def test_dispense_quantity_and_state_guards(store: Store, clinic: dict[str, int]) -> None:
    seed_medicine(store)
    row = prescribe(store, clinic, quantity_prescribed=10, repeats_authorised=0)
    with pytest.raises(ValidationError, match="may not exceed"):
        dispense(store, clinic, row["id"], quantity=11)
    with pytest.raises(ValidationError, match="quantity must be between"):
        dispense(store, clinic, row["id"], quantity=0)
    with pytest.raises(ValidationError, match="before the prescription was issued"):
        dispense(store, clinic, row["id"], dispensed_at="2026-04-30T10:00:00Z")
    dispense(store, clinic, row["id"], quantity=7)
    with pytest.raises(InvalidStateError, match="only 3 tablets remain authorised"):
        dispense(store, clinic, row["id"], quantity=10, dispensed_at="2026-05-02T10:00:00Z")
    receptionist = create_staff(
        store,
        actor=ACTOR,
        full_name="Rita",
        role="receptionist",
        email="rita@example.com",
    )
    with pytest.raises(ValidationError, match="veterinarian or nurse work"):
        dispense(store, clinic, row["id"], quantity=3, dispensed_by=receptionist["id"])
    expired = prescribe(
        store,
        clinic,
        issued_at="2025-01-01T09:00:00Z",
        expires_on="2025-06-01",
        repeats_authorised=0,
    )
    assert expired["effective_status"] == "expired"
    with pytest.raises(InvalidStateError, match="expired on 2025-06-01"):
        dispense(store, clinic, expired["id"], dispensed_at="2025-06-02T10:00:00Z")
    # Backdated into its validity, the same prescription fills.
    assert dispense(store, clinic, expired["id"], dispensed_at="2025-05-01T10:00:00Z")
    cancelled = prescribe(store, clinic, repeats_authorised=0)
    cancel_prescription(
        store,
        actor=ACTOR,
        prescription_id=cancelled["id"],
        reason="owner declined",
        cancelled_at="2026-05-02T09:00:00Z",
    )
    with pytest.raises(InvalidStateError, match="cancelled"):
        dispense(store, clinic, cancelled["id"], dispensed_at="2026-05-03T10:00:00Z")


def test_dispense_stock_shortage_is_atomic(store: Store, clinic: dict[str, int]) -> None:
    seed_medicine(store, lots=(("L1", "2027-01-01", 5),))
    row = prescribe(store, clinic)
    with pytest.raises(InvalidStateError, match="only 5 usable"):
        dispense(store, clinic, row["id"])
    assert list_dispensing_events(store) == []
    assert get_medicine(store, "AMOX")["quantity_on_hand"] == 5
    # Time passes and the only batch expires: FEFO refuses it.
    raw_sql(store, "UPDATE medicine_batches SET expires_on = '2026-04-01'")
    with pytest.raises(InvalidStateError, match="only 0 usable"):
        dispense(store, clinic, row["id"])
    assert list_dispensing_events(store) == []


def test_controlled_dispensing_witness(store: Store, clinic: dict[str, int]) -> None:
    seed_medicine(store, sku="KET", controlled=True, lots=(("K1", "2027-01-01", 20),))
    row = prescribe(
        store,
        clinic,
        sku="KET",
        dose_instructions="0.5 ml as directed",
        quantity_prescribed=5,
        repeats_authorised=0,
        quantity_per_day=None,
        warnings=None,
    )
    with pytest.raises(ValidationError, match="controlled; a witness is required"):
        dispense(store, clinic, row["id"])
    with pytest.raises(ValidationError, match="witness must differ"):
        dispense(store, clinic, row["id"], witness=ACTOR)
    result = dispense(store, clinic, row["id"], witness="second nurse")
    assert result["event"]["witness"] == "second nurse"
    assert "Controlled medicine - keep locked away." in result["label"]
    movement = store.connection.execute(
        "SELECT witness, animal_id FROM stock_movements WHERE kind = 'dispense'"
    ).fetchone()
    assert movement["witness"] == "second nurse"
    assert movement["animal_id"] == clinic["animal_id"]


def test_cancel_prescription(store: Store, clinic: dict[str, int]) -> None:
    seed_medicine(store)
    row = prescribe(store, clinic)
    with pytest.raises(ValidationError, match="reason must not be blank"):
        cancel_prescription(store, actor=ACTOR, prescription_id=row["id"], reason=" ")
    with pytest.raises(ValidationError, match="before the prescription was issued"):
        cancel_prescription(
            store,
            actor=ACTOR,
            prescription_id=row["id"],
            reason="too early",
            cancelled_at="2026-04-01T09:00:00Z",
        )
    cancelled = cancel_prescription(
        store,
        actor=ACTOR,
        prescription_id=row["id"],
        reason="changed therapy",
        cancelled_at="2026-05-03T09:00:00Z",
    )
    assert cancelled["status"] == "cancelled"
    assert cancelled["status_reason"] == "changed therapy"
    with pytest.raises(InvalidStateError, match="cannot become cancelled"):
        cancel_prescription(store, actor=ACTOR, prescription_id=row["id"], reason="again")


def request(store: Store, prescription_id: int, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "prescription_id": prescription_id,
        "requested_by": "Ada Lovelace",
        "channel": "phone",
        "requested_at": "2026-05-08T09:00:00Z",
    }
    values.update(overrides)
    return dict(request_refill(store, **values))


def decide(
    store: Store, clinic: dict[str, int], request_id: int, status: str, **overrides: Any
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "refill_request_id": request_id,
        "decided_by": clinic["veterinarian_id"],
        "new_status": status,
        "decided_at": "2026-05-08T10:00:00Z",
    }
    values.update(overrides)
    return dict(decide_refill_request(store, **values))


def test_refill_request_lifecycle(store: Store, clinic: dict[str, int]) -> None:
    seed_medicine(store)
    row = prescribe(store, clinic)
    dispense(store, clinic, row["id"])
    refill = request(store, row["id"], quantity_requested=14)
    assert set(refill) == set(RefillRequest.__annotations__)
    assert refill["status"] == "pending" and refill["decided_by_name"] is None
    with pytest.raises(ConflictError, match="already has a pending"):
        request(store, row["id"])
    with pytest.raises(ValidationError, match="not a veterinarian"):
        decide(store, clinic, refill["id"], "approved", decided_by=clinic["nurse_id"])
    approved = decide(store, clinic, refill["id"], "approved")
    assert approved["decided_by_name"] == "Grace Hopper"
    with pytest.raises(InvalidStateError, match="cannot become approved"):
        decide(store, clinic, refill["id"], "approved")
    result = dispense(
        store,
        clinic,
        row["id"],
        dispensed_at="2026-05-08T11:00:00Z",
        refill_request_id=refill["id"],
    )
    assert get_refill_request(store, refill["id"])["dispensing_event_id"] == result["event"]["id"]
    with pytest.raises(InvalidStateError, match="already fulfilled"):
        dispense(
            store,
            clinic,
            row["id"],
            dispensed_at="2026-05-09T11:00:00Z",
            refill_request_id=refill["id"],
        )
    second = request(store, row["id"], requested_at="2026-05-15T09:00:00Z")
    with pytest.raises(ValidationError, match="requires a reason"):
        decide(store, clinic, second["id"], "refused", decided_at="2026-05-15T10:00:00Z")
    refused = decide(
        store,
        clinic,
        second["id"],
        "refused",
        decided_at="2026-05-15T10:00:00Z",
        reason="needs a recheck first",
    )
    assert refused["decision_reason"] == "needs a recheck first"
    with pytest.raises(InvalidStateError, match="is refused"):
        dispense(
            store,
            clinic,
            row["id"],
            dispensed_at="2026-05-15T11:00:00Z",
            refill_request_id=second["id"],
        )
    assert [r["status"] for r in list_refill_requests(store, prescription_id=row["id"])] == [
        "approved",
        "refused",
    ]
    assert list_refill_requests(store, status="pending") == []


def test_refill_request_guards(store: Store, clinic: dict[str, int]) -> None:
    seed_medicine(store)
    row = prescribe(store, clinic)
    with pytest.raises(ValidationError, match="channel must be one of"):
        request(store, row["id"], channel="sms")
    with pytest.raises(ValidationError, match="may not exceed"):
        request(store, row["id"], quantity_requested=15)
    expired = prescribe(store, clinic, issued_at="2025-01-01T09:00:00Z", expires_on="2025-06-01")
    with pytest.raises(InvalidStateError, match="expired on 2025-06-01"):
        request(store, expired["id"], requested_at="2025-06-02T09:00:00Z")
    pending = request(store, expired["id"], requested_at="2025-05-01T09:00:00Z")
    with pytest.raises(InvalidStateError, match="cannot be approved"):
        decide(store, clinic, pending["id"], "approved", decided_at="2025-06-02T10:00:00Z")
    cancelled = prescribe(store, clinic)
    cancel_prescription(store, actor=ACTOR, prescription_id=cancelled["id"], reason="no longer")
    with pytest.raises(InvalidStateError, match="is cancelled"):
        request(store, cancelled["id"])
    with pytest.raises(NotFoundError, match="refill request 99"):
        get_refill_request(store, 99)
    with pytest.raises(ValidationError, match="before the request was made"):
        decide(
            store,
            clinic,
            request(store, row["id"])["id"],
            "approved",
            decided_at="2026-05-01T09:00:00Z",
        )


def test_refill_due_bases_and_adherence_gap(store: Store, clinic: dict[str, int]) -> None:
    medicine = seed_medicine(store)
    schedule = make_schedule(store, clinic, medicine_id=medicine["id"])
    linked = prescribe(store, clinic, schedule_id=schedule["id"])
    dispense(store, clinic, linked["id"])
    for due_on, taken in (("2026-05-01", True), ("2026-05-02", False), ("2026-05-03", False)):
        log_adherence(
            store,
            actor=ACTOR,
            schedule_id=schedule["id"],
            due_on=due_on,
            taken=taken,
            recorded_by="Ada",
        )
    due = refill_due(store, as_of="2026-05-08")
    assert [row["id"] for row in due] == [linked["id"]]
    assert set(due[0]) == set(RefillDue.__annotations__)
    assert due[0]["refill_due_on"] == "2026-05-08"
    assert due[0]["due_basis"] == "supply" and due[0]["days_overdue"] == 0
    assert due[0]["adherence_percent"] == 33.33 and due[0]["adherence_gap"] is True
    assert refill_due(store, as_of="2026-05-01", within_days=0) == []
    overdue = refill_due(store, as_of="2026-05-12", within_days=0)
    assert overdue[0]["days_overdue"] == 4
    first = prescribe(store, clinic, issued_at="2026-05-10T09:00:00Z")
    rows = refill_due(store, as_of="2026-05-12", within_days=0)
    assert {row["id"]: row["due_basis"] for row in rows}[first["id"]] == "first_fill"
    expiry = prescribe(
        store,
        clinic,
        quantity_per_day=None,
        issued_at="2026-05-10T09:00:00Z",
        expires_on="2026-05-20",
    )
    rows = refill_due(store, as_of="2026-05-20", within_days=0)
    assert {row["id"]: row["due_basis"] for row in rows}[expiry["id"]] == "expiry"
    # Once expired at the as-of date it leaves the actionable list.
    rows = refill_due(store, as_of="2026-05-21", within_days=365)
    assert expiry["id"] not in {row["id"] for row in rows}
    assert refill_due(store, as_of="2026-05-12", branch="MAIN")
    with pytest.raises(ValidationError, match="within days must be between"):
        refill_due(store, within_days=-1)


def test_summaries(store: Store, clinic: dict[str, int]) -> None:
    seed_medicine(store)
    seed_medicine(store, sku="KET", controlled=True, lots=(("K1", "2027-01-01", 20),))
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    row = prescribe(store, clinic)
    dispense(store, clinic, row["id"], label_printed=False)
    request(store, row["id"])
    branches = branch_summary(store)
    assert set(branches[0]) == set(PharmacyBranchSummary.__annotations__)
    main = next(item for item in branches if item["branch_code"] == "MAIN")
    north = next(item for item in branches if item["branch_code"] == "NORTH")
    assert main["prescriptions"] == 1 and main["quantity_dispensed"] == 14
    assert main["labels_not_printed"] == 1 and main["pending_refill_requests"] == 1
    assert north["prescriptions"] == 0 and north["dispensing_events"] == 0
    medicines = medicine_summary(store)
    assert set(medicines[0]) == set(PharmacyMedicineSummary.__annotations__)
    amox = next(item for item in medicines if item["sku"] == "AMOX")
    ket = next(item for item in medicines if item["sku"] == "KET")
    assert amox["animals"] == 1 and amox["quantity_dispensed"] == 14
    assert ket["controlled"] is True and ket["prescriptions"] == 0
    prescribers = prescriber_summary(store)
    assert set(prescribers[0]) == set(PharmacyPrescriberSummary.__annotations__)
    assert prescribers[0]["prescriber_name"] == "Grace Hopper"
    assert prescribers[0]["quantity_authorised"] == 42
    assert prescribers[0]["quantity_dispensed"] == 14
    period = branch_summary(store, from_date="2026-06-01", to_date="2026-06-30")
    assert next(i for i in period if i["branch_code"] == "MAIN")["prescriptions"] == 0
    assert medicine_summary(store, from_date="2026-05-01", to_date="2026-05-31")
    assert prescriber_summary(store, from_date="2026-05-01", to_date="2026-05-31")


def test_quality_checks(store: Store, clinic: dict[str, int]) -> None:
    seed_medicine(store)
    seed_medicine(store, sku="KET", controlled=True, lots=(("K1", "2027-01-01", 20),))
    expired = prescribe(store, clinic, issued_at="2025-01-01T09:00:00Z", expires_on="2025-06-01")
    findings = quality_findings(store, "prescription_expired_active", as_of="2025-06-02T12:00:00Z")
    assert [f["entity_id"] for f in findings] == [expired["id"]]
    row = prescribe(store, clinic)
    dispense(store, clinic, row["id"], label_printed=False)
    findings = quality_findings(store, "dispensing_without_label")
    assert [f["entity_id"] for f in findings] == [1]
    controlled = prescribe(store, clinic, sku="KET", quantity_prescribed=5, repeats_authorised=0)
    dispense(store, clinic, controlled["id"], witness="second nurse")
    assert quality_findings(store, "controlled_dispensing_without_witness") == []
    # The domain refuses a witnessless controlled fill; raw SQL seeds
    # the corruption the check exists to detect.
    raw_sql(store, "UPDATE dispensing_events SET witness = NULL WHERE id = 2")
    findings = quality_findings(store, "controlled_dispensing_without_witness")
    assert [f["entity_id"] for f in findings] == [2]
    assert quality_findings(store, "prescription_over_dispensed") == []
    raw_sql(
        store,
        "INSERT INTO dispensing_events (prescription_id, dispensed_by, dispensed_at,"
        " quantity, label_printed, created_by, created_at)"
        " VALUES (?, ?, '2026-05-02T10:00:00Z', 100, 1, 'reception', '2026-05-02T10:00:00Z')",
        (row["id"], clinic["nurse_id"]),
    )
    findings = quality_findings(store, "prescription_over_dispensed")
    assert [f["entity_id"] for f in findings] == [row["id"]]


def test_branch_deactivation_blocked_by_prescription(store: Store, clinic: dict[str, int]) -> None:
    seed_medicine(store)
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    row = prescribe(store, clinic, branch="NORTH", expires_on="2027-05-01")
    with pytest.raises(InvalidStateError, match="active prescription"):
        deactivate_branch(store, actor=ACTOR, ref="NORTH")
    cancel_prescription(store, actor=ACTOR, prescription_id=row["id"], reason="moved")
    assert deactivate_branch(store, actor=ACTOR, ref="NORTH")["status"] == "inactive"


def test_export_health_and_migration_38(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    seed_medicine(store)
    row = prescribe(store, clinic)
    dispense(store, clinic, row["id"], quantity=10)
    request(store, row["id"])
    assert store.schema_version == 38
    health = health_report(store)
    assert health["status"] == "ok"
    assert health["counts"]["prescriptions"] == 1
    assert health["counts"]["dispensing_events"] == 1
    assert health["counts"]["dispensing_event_batches"] == 1
    assert health["counts"]["refill_requests"] == 1
    assert_export_only(
        store,
        tmp_path,
        ("prescriptions", "dispensing_events", "dispensing_event_batches", "refill_requests"),
    )
    path = tmp_path / "old.db"
    seed_legacy_owner(database_at_schema(path, 37))
    with Store(path) as upgraded:
        assert upgraded.schema_version == 38
        assert {
            "prescriptions",
            "dispensing_events",
            "dispensing_event_batches",
            "refill_requests",
        } <= table_names(upgraded)


def test_pharmacy_flow_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    seed_cli_clinic(db)

    def run(command: str) -> Any:
        return ok_json_as(db, ACTOR, capsys, *shlex.split(command))

    run("staff add --name Alan --role nurse --email alan@example.com")
    run("medicine add --sku AMOX --name Amoxicillin --unit tablets --reorder-level 10")
    run("medicine receive --sku AMOX --lot L1 --expires-on 2027-12-01 --quantity 100")
    row = run(
        "pharmacy prescribe --animal-id 1 --prescriber-id 1 --sku AMOX"
        " --dose-instructions '1 tablet twice daily' --quantity 14 --repeats 2"
        " --quantity-per-day 2 --issued-at 2026-05-01T09:00:00Z --expires-on 2027-05-01"
        " --warnings 'Give with food'"
    )
    assert row["id"] == 1 and row["total_authorised"] == 42
    result = run("pharmacy dispense 1 --dispensed-by 2 --dispensed-at 2026-05-01T10:00:00Z")
    assert result["event"]["quantity"] == 14
    assert "Biscuit" in result["label"]
    assert run("pharmacy label 1")["label"] == result["label"]
    assert run("pharmacy show 1")["prescription"]["quantity_remaining"] == 28
    assert len(run("pharmacy list --status active")) == 1
    assert len(run("pharmacy events --prescription-id 1")) == 1
    refill = run(
        "pharmacy refill-request 1 --requested-by Ada --channel portal"
        " --requested-at 2026-05-08T09:00:00Z"
    )
    assert refill["status"] == "pending"
    assert len(run("pharmacy refill-list --status pending")) == 1
    approved = run("pharmacy refill-approve 1 --decided-by 1 --decided-at 2026-05-08T10:00:00Z")
    assert approved["status"] == "approved"
    due = run("pharmacy refill-due --as-of 2026-05-08 --within-days 0")
    assert [item["id"] for item in due] == [1]
    assert run("pharmacy branch-summary")[0]["quantity_dispensed"] == 14
    assert run("pharmacy medicine-summary")[0]["sku"] == "AMOX"
    assert run("pharmacy prescriber-summary")[0]["quantity_authorised"] == 42
    cancelled = run("pharmacy cancel 1 --reason 'changed therapy'")
    assert cancelled["status"] == "cancelled"
    code, err = err_cli_as(db, ACTOR, capsys, "pharmacy", "dispense", "1", "--dispensed-by", "2")
    assert code == 1 and "cancelled" in err
    code, err = err_cli_as(
        db,
        ACTOR,
        capsys,
        "pharmacy",
        "prescribe",
        "--animal-id",
        "1",
        "--prescriber-id",
        "2",
        "--sku",
        "AMOX",
        "--dose-instructions",
        "x",
        "--quantity",
        "1",
        "--expires-on",
        "2027-05-01",
    )
    assert code == 2 and "not a veterinarian" in err
