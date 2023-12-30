"""Anaesthesia: exact doses, controlled stock, vitals, complications, billing."""

from __future__ import annotations

from decimal import Decimal

import pytest

from vetora.anaesthesia import (
    administer_drug,
    calculate_dose_mg,
    cancel_drug,
    plan_drug,
)
from vetora.errors import ConflictError, InvalidStateError, ValidationError
from vetora.inventory import create_medicine, get_medicine
from vetora.invoice_drafts import invoice_from_surgery
from vetora.prices import create_price_item
from vetora.registry import create_animal
from vetora.stock import receive_stock
from vetora.stock_ledger import controlled_register
from vetora.store import Store
from vetora.surgery import schedule_case, update_checklist
from vetora.surgery_lifecycle import advance_case, discharge_case
from vetora.surgery_observations import (
    add_complication,
    record_vitals,
    resolve_complication,
    surgery_record,
    vitals_trend,
)
from vetora.surgery_procedures import create_procedure

ACTOR = "reception"


def admitted_case(store: Store, ids: dict[str, int], **overrides: object) -> int:
    values: dict[str, object] = {
        "actor": ACTOR,
        "animal_id": ids["animal_id"],
        "procedure_code": "SPAY",
        "surgeon_id": ids["veterinarian_id"],
        "anaesthetist_id": ids["nurse_id"],
        "theatre_room_id": ids["theatre_id"],
        "starts_at": "2026-02-01T09:00:00Z",
    }
    values.update(overrides)
    case = schedule_case(store, **values)  # type: ignore[arg-type]
    advance_case(store, actor=ACTOR, case_id=int(case["id"]), new_status="admitted")
    return int(case["id"])


def test_dose_arithmetic_is_exact_decimal() -> None:
    assert calculate_dose_mg(8200, Decimal("5.5")) == Decimal("45.1")
    assert calculate_dose_mg(3333, Decimal("0.1")) == Decimal("0.3333")
    assert calculate_dose_mg(1000, Decimal("2.25")) == Decimal("2.25")
    with pytest.raises(ValidationError, match="no weight recorded"):
        calculate_dose_mg(None, Decimal("5"))


def test_plan_refuses_missing_weight_until_recorded(store: Store, theatre: dict[str, int]) -> None:
    create_medicine(store, actor=ACTOR, sku="KET", name="Ketamine", unit="vials")
    light = create_animal(
        store, actor=ACTOR, owner_id=theatre["owner_id"], name="Pip", species="cat"
    )
    case_id = admitted_case(store, theatre, animal_id=light["id"])
    with pytest.raises(ValidationError, match="no weight recorded"):
        plan_drug(store, actor=ACTOR, case_id=case_id, sku="KET", dose_mg_per_kg="5")
    update_checklist(store, actor=ACTOR, case_id=case_id, weight_grams=3333)
    drug = plan_drug(
        store,
        actor=ACTOR,
        case_id=case_id,
        sku="KET",
        dose_mg_per_kg="0.1",
        concentration_mg_per_ml="10",
    )
    assert drug["planned_dose_mg"] == "0.3333"
    assert drug["planned_volume_ml"] == "0.033"
    with pytest.raises(ValidationError, match="plain decimal"):
        plan_drug(store, actor=ACTOR, case_id=case_id, sku="KET", dose_mg_per_kg="5e-1")


def test_controlled_drug_witness_fefo_and_register(store: Store, theatre: dict[str, int]) -> None:
    create_medicine(store, actor=ACTOR, sku="KET", name="Ketamine", unit="vials", controlled=True)
    receive_stock(
        store,
        actor=ACTOR,
        sku="KET",
        lot="LATE",
        expires_on="2027-06-01",
        quantity=5,
        witness="wanda",
    )
    receive_stock(
        store,
        actor=ACTOR,
        sku="KET",
        lot="EARLY",
        expires_on="2027-01-01",
        quantity=1,
        witness="wanda",
    )
    case_id = admitted_case(store, theatre)
    drug = plan_drug(
        store,
        actor=ACTOR,
        case_id=case_id,
        sku="KET",
        dose_mg_per_kg="5.5",
        concentration_mg_per_ml="100",
        quantity_units=2,
    )
    assert drug["planned_dose_mg"] == "45.1" and drug["planned_volume_ml"] == "0.451"
    with pytest.raises(ValidationError, match="witness is required"):
        administer_drug(store, actor=ACTOR, drug_id=int(drug["id"]))
    with pytest.raises(ValidationError, match="must differ from the actor"):
        administer_drug(store, actor=ACTOR, drug_id=int(drug["id"]), witness=ACTOR)
    done = administer_drug(
        store,
        actor=ACTOR,
        drug_id=int(drug["id"]),
        witness="alan",
        administered_at="2026-02-01T09:05:00Z",
        dose_mg_per_kg="5",
    )
    assert done["status"] == "administered" and done["administered_dose_mg"] == "41"
    assert get_medicine(store, "KET")["quantity_on_hand"] == 4
    register = [row for row in controlled_register(store, sku="KET") if row["kind"] == "dispense"]
    # FEFO: the early lot empties first, then the later lot.
    assert [(row["lot"], row["quantity_delta"]) for row in register] == [
        ("EARLY", -1),
        ("LATE", -1),
    ]
    assert all(row["surgery_case_id"] == case_id for row in register)
    assert all(row["witness"] == "alan" for row in register)
    with pytest.raises(InvalidStateError, match="is final"):
        administer_drug(store, actor=ACTOR, drug_id=int(drug["id"]), witness="alan")
    with pytest.raises(InvalidStateError, match="is final"):
        cancel_drug(store, actor=ACTOR, drug_id=int(drug["id"]))


def test_insufficient_stock_rolls_back_administration(
    store: Store, theatre: dict[str, int]
) -> None:
    create_medicine(store, actor=ACTOR, sku="PROP", name="Propofol", unit="ampoules")
    receive_stock(store, actor=ACTOR, sku="PROP", lot="P1", expires_on="2027-01-01", quantity=1)
    case_id = admitted_case(store, theatre)
    drug = plan_drug(
        store, actor=ACTOR, case_id=case_id, sku="PROP", dose_mg_per_kg="4", quantity_units=3
    )
    with pytest.raises(InvalidStateError, match="cannot dispense 3"):
        administer_drug(
            store, actor=ACTOR, drug_id=int(drug["id"]), administered_at="2026-02-01T09:05:00Z"
        )
    record = surgery_record(store, case_id)
    assert record["drugs"][0]["status"] == "planned"
    assert get_medicine(store, "PROP")["quantity_on_hand"] == 1
    # Discharge refuses while a planned drug is unresolved.
    update_checklist(
        store,
        actor=ACTOR,
        case_id=case_id,
        fasting_confirmed=True,
        consent_signed=True,
        bloodwork_done=True,
    )
    for status in ("anaesthetised", "in_progress", "recovery"):
        advance_case(store, actor=ACTOR, case_id=case_id, new_status=status)
    with pytest.raises(InvalidStateError, match="planned drug"):
        discharge_case(store, actor=ACTOR, case_id=case_id, instructions="rest")
    cancel_drug(store, actor=ACTOR, drug_id=int(drug["id"]))
    assert (
        discharge_case(store, actor=ACTOR, case_id=case_id, instructions="rest")["status"]
        == "discharged"
    )


def test_vitals_ranges_and_trend(store: Store, theatre: dict[str, int]) -> None:
    case_id = admitted_case(store, theatre)
    bad = [
        {"heart_rate_bpm": 9},
        {"heart_rate_bpm": 301},
        {"respiratory_rate": 1},
        {"spo2_percent": 49},
        {"spo2_percent": 101},
        {"temperature_c": "29.9"},
        {"temperature_c": "45.1"},
        {"temperature_c": "38.55"},
        {"systolic_bp": 39},
        {"diastolic_bp": 201},
        {"systolic_bp": 70, "diastolic_bp": 70},
        {},
    ]
    for values in bad:
        with pytest.raises(ValidationError):
            record_vitals(
                store, actor=ACTOR, case_id=case_id, recorded_at="2026-02-01T09:10:00Z", **values
            )  # type: ignore[arg-type]
    record_vitals(
        store,
        actor=ACTOR,
        case_id=case_id,
        recorded_at="2026-02-01T09:10:00Z",
        heart_rate_bpm=120,
        respiratory_rate=20,
        spo2_percent=98,
        temperature_c="38.5",
        systolic_bp=110,
        diastolic_bp=70,
    )
    record_vitals(
        store,
        actor=ACTOR,
        case_id=case_id,
        recorded_at="2026-02-01T09:20:00Z",
        heart_rate_bpm=100,
        spo2_percent=97,
        temperature_c="38.2",
    )
    trend = vitals_trend(store, case_id)
    assert trend["observations"] == 2
    assert trend["heart_rate_bpm"] == {"min": 100, "max": 120, "count": 2, "latest": 100}
    # Latest is the latest recorded value of that metric, not the last row's gap.
    assert trend["systolic_bp"] == {"min": 110, "max": 110, "count": 1, "latest": 110}
    assert trend["temperature_c"] == {"min": "38.2", "max": "38.5", "count": 2, "latest": "38.2"}
    assert trend["latest_recorded_at"] == "2026-02-01T09:20:00Z"
    assert surgery_record(store, case_id)["vitals"][0]["temperature_c"] == "38.5"


def test_complications_log_and_resolution(store: Store, theatre: dict[str, int]) -> None:
    case_id = admitted_case(store, theatre)
    complication = add_complication(
        store,
        actor=ACTOR,
        case_id=case_id,
        description="hypotension",
        severity="severe",
        recorded_at="2026-02-01T09:30:00Z",
    )
    with pytest.raises(ValidationError, match="must not be before"):
        resolve_complication(
            store,
            actor=ACTOR,
            complication_id=int(complication["id"]),
            resolved_at="2026-02-01T09:00:00Z",
        )
    resolved = resolve_complication(
        store,
        actor=ACTOR,
        complication_id=int(complication["id"]),
        resolved_at="2026-02-01T10:00:00Z",
    )
    assert resolved["resolved_at"] == "2026-02-01T10:00:00Z"
    with pytest.raises(InvalidStateError, match="already resolved"):
        resolve_complication(store, actor=ACTOR, complication_id=int(complication["id"]))


def discharged_case(store: Store, ids: dict[str, int]) -> int:
    case_id = admitted_case(store, ids)
    update_checklist(
        store,
        actor=ACTOR,
        case_id=case_id,
        fasting_confirmed=True,
        consent_signed=True,
        bloodwork_done=True,
    )
    for status in ("anaesthetised", "in_progress", "recovery"):
        advance_case(store, actor=ACTOR, case_id=case_id, new_status=status)
    discharge_case(store, actor=ACTOR, case_id=case_id, instructions="rest")
    return case_id


def test_invoice_from_surgery_exact_lines_and_once(store: Store, theatre: dict[str, int]) -> None:
    create_price_item(store, actor=ACTOR, code="SPAY-FEE", name="Spay fee", unit_price="450.00")
    create_price_item(store, actor=ACTOR, code="KET-FEE", name="Ketamine vial", unit_price="12.50")
    create_procedure(
        store,
        actor=ACTOR,
        code="DENTAL",
        name="Dental",
        typical_duration_minutes=45,
        price_code="SPAY-FEE",
    )
    create_medicine(store, actor=ACTOR, sku="KET", name="Ketamine", unit="vials", controlled=True)
    receive_stock(
        store,
        actor=ACTOR,
        sku="KET",
        lot="L1",
        expires_on="2027-01-01",
        quantity=5,
        witness="wanda",
    )
    case_id = admitted_case(store, theatre, procedure_code="DENTAL")
    drug = plan_drug(
        store,
        actor=ACTOR,
        case_id=case_id,
        sku="KET",
        dose_mg_per_kg="5.5",
        quantity_units=2,
        price_code="KET-FEE",
    )
    administer_drug(
        store,
        actor=ACTOR,
        drug_id=int(drug["id"]),
        witness="alan",
        administered_at="2026-02-01T09:05:00Z",
    )
    with pytest.raises(InvalidStateError, match="only a discharged case"):
        invoice_from_surgery(store, actor=ACTOR, case_id=case_id)
    update_checklist(
        store,
        actor=ACTOR,
        case_id=case_id,
        fasting_confirmed=True,
        consent_signed=True,
        bloodwork_done=True,
    )
    for status in ("anaesthetised", "in_progress", "recovery"):
        advance_case(store, actor=ACTOR, case_id=case_id, new_status=status)
    discharge_case(store, actor=ACTOR, case_id=case_id, instructions="rest")
    detail = invoice_from_surgery(store, actor=ACTOR, case_id=case_id)
    assert detail["invoice"]["surgery_case_id"] == case_id
    assert detail["invoice"]["subtotal_cents"] == 45000 + 2 * 1250
    assert [line["price_code"] for line in detail["lines"]] == ["SPAY-FEE", "KET-FEE"]
    with pytest.raises(ConflictError, match="already has an invoice"):
        invoice_from_surgery(store, actor=ACTOR, case_id=case_id)


def test_invoice_refuses_unpriced_procedure_or_drug(store: Store, theatre: dict[str, int]) -> None:
    case_id = discharged_case(store, theatre)
    with pytest.raises(InvalidStateError, match="has no price code"):
        invoice_from_surgery(store, actor=ACTOR, case_id=case_id)
