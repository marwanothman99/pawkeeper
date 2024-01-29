"""Controlled-drug audit: proof, witness, waste, activity, chain, cases."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from tests.conftest import (
    ACTOR,
    advance_surgery,
    complete_surgery_checklist,
    database_at_schema,
    schedule_surgery_case,
)

from vetora.anaesthesia import administer_drug, plan_drug
from vetora.branches import create_branch
from vetora.controlled_audit import register_extract, witness_audit
from vetora.controlled_cases import (
    add_investigation_note,
    escalate_investigation,
    get_investigation,
    list_investigations,
    open_investigation,
    resolve_investigation,
    start_investigation,
)
from vetora.controlled_export import export_register, verify_register_export
from vetora.controlled_reports import activity_report, waste_audit
from vetora.controlled_signoffs import list_signoffs, signoff_reconciliation
from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from vetora.inventory import create_medicine
from vetora.stock import adjust_stock, dispense, receive_stock
from vetora.stock_counts import (
    complete_stock_count,
    record_counted_quantity,
    start_stock_count,
)
from vetora.stock_transfer import transfer_stock
from vetora.store import Store

TODAY = datetime.now(timezone.utc).date()
DAY = TODAY.isoformat()
YESTERDAY = (TODAY - timedelta(days=1)).isoformat()
TOMORROW = (TODAY + timedelta(days=1)).isoformat()


def stocked(store: Store, quantity: int = 10) -> None:
    create_medicine(store, actor=ACTOR, sku="KET", name="Ketamine", unit="vials", controlled=True)
    receive_stock(
        store,
        actor="nurse-a",
        sku="KET",
        lot="L1",
        expires_on="2099-01-01",
        quantity=quantity,
        witness="nurse-b",
    )


def test_register_proof_opening_movements_closing_exact(
    store: Store, clinic: dict[str, int]
) -> None:
    stocked(store)
    dispense(
        store,
        actor="nurse-a",
        sku="KET",
        quantity=3,
        animal_id=clinic["animal_id"],
        witness="nurse-b",
    )
    adjust_stock(
        store,
        actor="nurse-a",
        sku="KET",
        lot="L1",
        delta=-2,
        kind="waste",
        reason="broken vial",
        witness="nurse-b",
    )
    extract = register_extract(store, from_date=DAY, to_date=DAY, sku="KET")
    assert extract["failed"] == 0 and extract["findings"] == []
    assert extract["proofs"] == [
        {
            "branch_code": "MAIN",
            "sku": "KET",
            "unit": "vials",
            "opening_units": 0,
            "movement_units": 5,
            "closing_units": 5,
            "balanced": True,
        }
    ]
    assert [(e["kind"], e["quantity_delta"], e["balance_after"]) for e in extract["entries"]] == [
        ("receive", 10, 10),
        ("dispense", -3, 7),
        ("waste", -2, 5),
    ]
    # A period after every movement: opening carries the balance forward.
    later = register_extract(store, from_date=TOMORROW, to_date=TOMORROW)
    assert later["entries"] == []
    assert later["proofs"][0]["opening_units"] == 5
    assert later["proofs"][0]["closing_units"] == 5
    with pytest.raises(ValidationError, match="not a controlled"):
        create_medicine(store, actor=ACTOR, sku="AMOX", name="Amox", unit="tabs")
        register_extract(store, from_date=DAY, to_date=DAY, sku="AMOX")


def test_balance_break_and_batch_mismatch_are_typed_findings(store: Store) -> None:
    stocked(store)
    adjust_stock(
        store,
        actor="nurse-a",
        sku="KET",
        lot="L1",
        delta=-2,
        kind="waste",
        reason="broken vial",
        witness="nurse-b",
    )
    # Raw tampering: the domain cannot write a broken balance chain.
    store.connection.execute("UPDATE stock_movements SET balance_after = 99 WHERE kind = 'waste'")
    store.connection.commit()
    extract = register_extract(store, from_date=DAY, to_date=DAY)
    assert extract["failed"] == 2
    assert extract["proofs"][0]["balanced"] is False
    by_kind = {f["finding"]: f for f in extract["findings"]}
    assert by_kind["balance_break"]["expected_balance"] == 8
    assert by_kind["balance_break"]["balance_after"] == 99
    assert by_kind["batch_balance_mismatch"]["quantity_on_hand"] == 8
    assert by_kind["batch_balance_mismatch"]["last_recorded_balance"] == 99


def test_witness_audit_gaps_and_surgery_administrations(
    store: Store, theatre: dict[str, int]
) -> None:
    stocked(store, quantity=20)
    case = schedule_surgery_case(store, theatre)
    complete_surgery_checklist(store, int(case["id"]))
    advance_surgery(store, int(case["id"]), "admitted")
    drug = plan_drug(
        store, actor=ACTOR, case_id=int(case["id"]), sku="KET", dose_mg_per_kg="5", quantity_units=2
    )
    administer_drug(
        store,
        actor="nurse-a",
        drug_id=int(drug["id"]),
        witness="nurse-b",
        administered_at=f"{DAY}T10:00:00Z",
    )
    assert witness_audit(store, from_date=DAY, to_date=DAY)["failed"] == 0
    # Raw gaps the domain refuses to create: a missing witness, a
    # witness equal to the actor, and an administered drug whose
    # stock movement does not exist.
    store.connection.execute("UPDATE stock_movements SET witness = NULL WHERE kind = 'receive'")
    store.connection.execute(
        "UPDATE anaesthesia_drugs SET witness = administered_by WHERE id = ?", (drug["id"],)
    )
    store.connection.execute(
        "INSERT INTO anaesthesia_drugs (case_id, medicine_id, status,"
        " dose_mg_per_kg, planned_dose_mg, quantity_units, administered_by,"
        " administered_at, witness, created_at)"
        " SELECT ?, id, 'administered', '5', '41', 1, 'nurse-a', ?, 'nurse-b', ?"
        " FROM medicines WHERE sku = 'KET'",
        (case["id"], f"{DAY}T11:00:00Z", f"{DAY}T11:00:00Z"),
    )
    store.connection.commit()
    audit = witness_audit(store, from_date=DAY, to_date=DAY)
    assert sorted(f["finding"] for f in audit["findings"]) == [
        "missing_witness",
        "witness_is_actor",
    ]
    # The orphan administration shares case+medicine with the real
    # dispense, so remove that movement's link to expose it.
    store.connection.execute(
        "UPDATE stock_movements SET surgery_case_id = NULL" " WHERE surgery_case_id IS NOT NULL"
    )
    store.connection.commit()
    audit = witness_audit(store, from_date=DAY, to_date=DAY)
    # One typed finding per administration: the witness gap is
    # reported for the real drug, the orphan reports its missing
    # movement.
    assert sorted(f["finding"] for f in audit["findings"]) == [
        "administration_without_movement",
        "missing_witness",
        "witness_is_actor",
    ]
    assert audit["failed"] == 3


def test_waste_and_expiry_audit_exact(store: Store) -> None:
    stocked(store)
    receive_stock(
        store,
        actor="nurse-a",
        sku="KET",
        lot="OLD",
        expires_on=TODAY.isoformat(),
        quantity=4,
        witness="nurse-b",
    )
    adjust_stock(
        store,
        actor="nurse-a",
        sku="KET",
        lot="L1",
        delta=-2,
        kind="waste",
        reason="broken vial",
        witness="nurse-b",
    )
    adjust_stock(
        store,
        actor="nurse-a",
        sku="KET",
        lot="L1",
        delta=-1,
        kind="waste",
        reason="broken vial",
        witness="nurse-c",
    )
    adjust_stock(
        store,
        actor="nurse-a",
        sku="KET",
        lot="L1",
        delta=-3,
        kind="waste",
        reason="expired",
        witness="nurse-b",
    )
    report = waste_audit(store, from_date=DAY, to_date=DAY)
    assert report["total_units_wasted"] == 6
    assert [
        (r["reason"], r["witness"], r["movements"], r["units_wasted"]) for r in report["wasted"]
    ] == [
        ("broken vial", "nurse-b", 1, 2),
        ("broken vial", "nurse-c", 1, 1),
        ("expired", "nurse-b", 1, 3),
    ]
    assert [(r["lot"], r["quantity_on_hand"]) for r in report["expired_on_hand"]] == [("OLD", 4)]


def test_activity_patterns_at_documented_thresholds(store: Store) -> None:
    stocked(store, quantity=100)
    for _ in range(5):
        adjust_stock(
            store,
            actor="nurse-a",
            sku="KET",
            lot="L1",
            delta=-1,
            kind="waste",
            reason="spillage",
            witness="nurse-b",
        )
    # Raw backdating: the domain stamps movements when they happen, so
    # after-hours rows can only be seeded by rewriting created_at.
    store.connection.execute(
        "UPDATE stock_movements SET created_at = ? WHERE kind = 'waste'", (f"{DAY}T02:30:00Z",)
    )
    store.connection.commit()
    report = activity_report(store, from_date=DAY, to_date=DAY)
    patterns = {(f["pattern"], f["actor"]) for f in report["findings"]}
    assert patterns == {
        ("same_actor_witness_pair", "nurse-a"),
        ("after_hours_movements", "nurse-a"),
        ("witness_concentration", "nurse-a"),
    }
    pair = next(f for f in report["findings"] if f["pattern"] == "same_actor_witness_pair")
    assert pair["movements"] == 6 and pair["threshold"] == 5  # receive + 5 waste
    concentration = next(f for f in report["findings"] if f["pattern"] == "witness_concentration")
    assert concentration["actor_movements"] == 6
    # Below every threshold there is nothing to review.
    quiet = activity_report(store, from_date=YESTERDAY, to_date=YESTERDAY)
    assert quiet["findings"] == [] and quiet["failed"] == 0


def test_hash_chain_export_verify_and_tamper_detection(store: Store, tmp_path: Path) -> None:
    stocked(store)
    adjust_stock(
        store,
        actor="nurse-a",
        sku="KET",
        lot="L1",
        delta=-2,
        kind="waste",
        reason="=broken vial",
        witness="nurse-b",
    )
    for fmt in ("json", "csv"):
        out = tmp_path / f"register.{fmt}"
        result = export_register(
            store, from_date=DAY, to_date=DAY, export_format=fmt, out_path=str(out)
        )
        assert result["entries"] == 2 and result["failed"] == 0
        assert len(result["head_hash"]) == 64
        verified = verify_register_export(in_path=str(out), export_format=fmt)
        assert verified["valid"] is True and verified["failed"] == 0
        assert verified["head_hash"] == result["head_hash"]
    # Mutating a copy breaks the chain at the mutated entry.
    payload = json.loads((tmp_path / "register.json").read_text(encoding="utf-8"))
    payload["entries"][1]["quantity_delta"] = -1
    tampered = tmp_path / "tampered.json"
    tampered.write_text(json.dumps(payload), encoding="utf-8")
    broken = verify_register_export(in_path=str(tampered), export_format="json")
    assert broken["valid"] is False and broken["failed"] == 1
    assert broken["first_break_movement_id"] == payload["entries"][1]["movement_id"]
    # Deleting an entry breaks the next link; garbage refuses typed.
    payload["entries"] = payload["entries"][1:]
    tampered.write_text(json.dumps(payload), encoding="utf-8")
    assert verify_register_export(in_path=str(tampered), export_format="json")["valid"] is False
    tampered.write_text("not json", encoding="utf-8")
    with pytest.raises(ValidationError, match="not valid JSON"):
        verify_register_export(in_path=str(tampered), export_format="json")
    with pytest.raises(ValidationError, match="cannot read"):
        verify_register_export(in_path=str(tmp_path / "nope.json"), export_format="json")


def test_investigation_lifecycle_and_segregation(store: Store) -> None:
    stocked(store)
    case = open_investigation(
        store,
        actor="nurse-a",
        sku="KET",
        variance_units=-2,
        note="two vials unaccounted at handover",
    )
    assert case["status"] == "open" and case["source"] == "manual"
    assert [n["note"] for n in case["notes"]] == ["two vials unaccounted at handover"]
    with pytest.raises(InvalidStateError, match="only an investigating"):
        resolve_investigation(
            store, actor="mgr", investigation_id=case["id"], resolution="found them"
        )
    start_investigation(store, actor="nurse-a", investigation_id=case["id"])
    add_investigation_note(
        store, actor="nurse-a", investigation_id=case["id"], note="checked the theatre fridge"
    )
    with pytest.raises(InvalidStateError, match="cannot resolve their own"):
        resolve_investigation(
            store, actor="nurse-a", investigation_id=case["id"], resolution="found them"
        )
    escalate_investigation(
        store, actor="nurse-a", investigation_id=case["id"], reason="still missing after recount"
    )
    start_investigation(store, actor="mgr-b", investigation_id=case["id"])
    resolved = resolve_investigation(
        store,
        actor="mgr",
        investigation_id=case["id"],
        resolution="waste log entry found; retrained",
    )
    assert resolved["status"] == "resolved" and resolved["resolved_by"] == "mgr"
    assert [n["author"] for n in resolved["notes"]] == ["nurse-a", "nurse-a", "nurse-a", "mgr"]
    with pytest.raises(InvalidStateError, match="resolved"):
        add_investigation_note(store, actor="mgr", investigation_id=case["id"], note="late note")
    assert [c["id"] for c in list_investigations(store, status="resolved")] == [case["id"]]
    with pytest.raises(NotFoundError):
        get_investigation(store, 999)
    with pytest.raises(ValidationError, match="non-zero"):
        open_investigation(store, actor="nurse-a", sku="KET", variance_units=0, note="nothing")


def test_investigation_from_stock_count_variance(store: Store) -> None:
    stocked(store)
    count = start_stock_count(store, actor="nurse-a", counted_on=DAY)
    record_counted_quantity(
        store, actor="nurse-a", count_id=count["id"], sku="KET", lot="L1", quantity=7
    )
    case = open_investigation(
        store, actor="mgr", sku="KET", stock_count_id=count["id"], note="count is three short"
    )
    assert case["variance_units"] == -3 and case["source"] == "stock_count"
    assert case["branch_code"] == "MAIN"
    with pytest.raises(ValidationError, match="disagree"):
        open_investigation(
            store,
            actor="mgr",
            sku="KET",
            stock_count_id=count["id"],
            variance_units=-1,
            note="wrong variance",
        )
    complete_stock_count(store, actor="nurse-a", count_id=count["id"], witness="nurse-b")
    count2 = start_stock_count(store, actor="nurse-a", counted_on=DAY)
    record_counted_quantity(
        store, actor="nurse-a", count_id=count2["id"], sku="KET", lot="L1", quantity=7
    )
    with pytest.raises(InvalidStateError, match="no variance"):
        open_investigation(
            store, actor="mgr", sku="KET", stock_count_id=count2["id"], note="nothing wrong"
        )


def test_signoff_variance_cents_investigation_and_period_guard(store: Store) -> None:
    stocked(store)
    with pytest.raises(ValidationError, match="different people"):
        signoff_reconciliation(
            store,
            actor="mgr",
            sku="KET",
            counted_quantity=8,
            counted_by="mgr",
            unit_price="12.50",
            period_start=YESTERDAY,
            period_end=DAY,
        )
    with pytest.raises(ValidationError, match="not ended yet"):
        signoff_reconciliation(
            store,
            actor="mgr",
            sku="KET",
            counted_quantity=8,
            counted_by="nurse-a",
            unit_price="12.50",
            period_start=DAY,
            period_end=TOMORROW,
        )
    signoff = signoff_reconciliation(
        store,
        actor="mgr",
        sku="KET",
        counted_quantity=8,
        counted_by="nurse-a",
        unit_price="12.50",
        period_start=YESTERDAY,
        period_end=DAY,
    )
    assert signoff["book_quantity"] == 10 and signoff["variance_units"] == -2
    assert signoff["variance_cents"] == -2500 and signoff["variance"] == "-25.00"
    assert signoff["unit"] == "vials" and signoff["unit_price"] == "12.50"
    assert signoff["investigation_id"] is not None
    case = get_investigation(store, int(signoff["investigation_id"]))
    assert case["source"] == "signoff" and case["variance_units"] == -2
    with pytest.raises(ConflictError, match="already signed off"):
        signoff_reconciliation(
            store,
            actor="mgr",
            sku="KET",
            counted_quantity=8,
            counted_by="nurse-a",
            unit_price="12.50",
            period_start=YESTERDAY,
            period_end=DAY,
        )
    # The signed period is closed: every movement path refuses today.
    with pytest.raises(InvalidStateError, match="signed off through"):
        receive_stock(
            store,
            actor="nurse-a",
            sku="KET",
            lot="L2",
            expires_on="2099-01-01",
            quantity=1,
            witness="nurse-b",
        )
    with pytest.raises(InvalidStateError, match="closed period"):
        adjust_stock(
            store,
            actor="nurse-a",
            sku="KET",
            lot="L1",
            delta=-1,
            kind="waste",
            reason="spillage",
            witness="nurse-b",
        )
    assert [s["id"] for s in list_signoffs(store, sku="KET")] == [signoff["id"]]


def test_signoff_for_past_period_does_not_block_today(store: Store) -> None:
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    stocked(store)
    transfer_stock(
        store,
        actor="nurse-a",
        sku="KET",
        quantity=4,
        from_branch="MAIN",
        to_branch="NORTH",
        witness="nurse-b",
    )
    # Book at yesterday's end excludes today's movements entirely.
    signoff = signoff_reconciliation(
        store,
        actor="mgr",
        sku="KET",
        counted_quantity=0,
        counted_by="nurse-a",
        unit_price="1.00",
        period_start=YESTERDAY,
        period_end=YESTERDAY,
        branch="NORTH",
    )
    assert signoff["book_quantity"] == 0 and signoff["variance_units"] == 0
    assert signoff["investigation_id"] is None
    receive_stock(
        store,
        actor="nurse-a",
        sku="KET",
        lot="N1",
        expires_on="2099-01-01",
        quantity=1,
        witness="nurse-b",
        branch="NORTH",
    )
    extract = register_extract(store, from_date=DAY, to_date=DAY, branch="NORTH")
    assert extract["proofs"] == [
        {
            "branch_code": "NORTH",
            "sku": "KET",
            "unit": "vials",
            "opening_units": 0,
            "movement_units": 5,
            "closing_units": 5,
            "balanced": True,
        }
    ]


def test_migration_19_upgrades_live_schema_18_data(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    connection = database_at_schema(path, 18)
    connection.execute(
        "INSERT INTO medicines (id, sku, name, unit, controlled, reorder_level,"
        " created_at) VALUES (1, 'KET', 'Ketamine', 'vials', 1, 0, ?)",
        (f"{DAY}T09:00:00Z",),
    )
    connection.commit()
    connection.close()
    with Store(path) as store:
        assert store.schema_version == 19
        receive_stock(
            store,
            actor="nurse-a",
            sku="KET",
            lot="L1",
            expires_on="2099-01-01",
            quantity=3,
            witness="nurse-b",
        )
        signoff = signoff_reconciliation(
            store,
            actor="mgr",
            sku="KET",
            counted_quantity=3,
            counted_by="nurse-a",
            unit_price="2.00",
            period_start=DAY,
            period_end=DAY,
        )
        assert signoff["variance_units"] == 0
