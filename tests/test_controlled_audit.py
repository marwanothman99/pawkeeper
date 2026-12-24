"""Controlled-drug audit: proof, witness, waste, activity, chain, cases."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from pawkeeper.anaesthesia import administer_drug, plan_drug
from pawkeeper.branches import create_branch
from pawkeeper.controlled_audit import AuditPeriod, register_extract, witness_audit
from pawkeeper.controlled_cases import (
    add_investigation_note,
    escalate_investigation,
    get_investigation,
    list_investigations,
    open_investigation,
    resolve_investigation,
    start_investigation,
)
from pawkeeper.controlled_export import export_register, verify_register_export
from pawkeeper.controlled_reports import activity_report, waste_audit
from pawkeeper.controlled_signoffs import list_signoffs, signoff_reconciliation
from pawkeeper.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from pawkeeper.inventory import create_medicine
from pawkeeper.stock import adjust_stock, dispense, receive_stock
from pawkeeper.stock_counts import complete_stock_count, record_counted_quantity, start_stock_count
from pawkeeper.stock_transfer import transfer_stock
from pawkeeper.store import Store
from tests.conftest import (
    ACTOR,
    advance_surgery,
    complete_surgery_checklist,
    database_at_schema,
    schedule_surgery_case,
)

TODAY = datetime.now(timezone.utc).date()
DAY = TODAY.isoformat()
PERIOD = AuditPeriod(from_date=DAY, to_date=DAY)
YESTERDAY = (TODAY - timedelta(days=1)).isoformat()
TOMORROW = (TODAY + timedelta(days=1)).isoformat()


def stocked(store: Store, quantity: int = 10) -> None:
    create_medicine(store, actor=ACTOR, sku="KET", name="Ketamine", unit="vials", controlled=True)
    receive(store, "L1", quantity)


def proof(branch_code: str, opening: int, movements: int) -> dict[str, object]:
    return {
        "branch_code": branch_code,
        "sku": "KET",
        "unit": "vials",
        "opening_units": opening,
        "movement_units": movements,
        "closing_units": opening + movements,
        "balanced": True,
    }


def waste(store: Store, delta: int, reason: str = "broken vial", witness: str = "nurse-b") -> None:
    adjust_stock(
        store,
        actor="nurse-a",
        sku="KET",
        lot="L1",
        delta=delta,
        kind="waste",
        reason=reason,
        witness=witness,
    )


def receive(store: Store, lot: str, quantity: int, **extra: object) -> None:
    receive_stock(
        store,
        actor="nurse-a",
        sku="KET",
        lot=lot,
        expires_on="2099-01-01",
        quantity=quantity,
        witness="nurse-b",
        **extra,
    )  # type: ignore[arg-type]


def sign_off(store: Store, counted: int, **extra: object) -> dict[str, object]:
    values: dict[str, object] = {
        "actor": "mgr",
        "sku": "KET",
        "counted_quantity": counted,
        "counted_by": "nurse-a",
        "unit_price": "12.50",
        "period_start": YESTERDAY,
        "period_end": DAY,
    }
    values.update(extra)
    return signoff_reconciliation(store, **values)  # type: ignore[arg-type]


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
    waste(store, -2)
    extract = register_extract(store, AuditPeriod(DAY, DAY, sku="KET"))
    assert extract["failed"] == 0 and extract["findings"] == []
    assert extract["proofs"] == [proof("MAIN", 0, 5)]
    assert [(e["kind"], e["quantity_delta"], e["balance_after"]) for e in extract["entries"]] == [
        ("receive", 10, 10),
        ("dispense", -3, 7),
        ("waste", -2, 5),
    ]
    # A period after every movement: opening carries the balance forward.
    later = register_extract(store, AuditPeriod(TOMORROW, TOMORROW))
    assert later["entries"] == []
    assert later["proofs"][0]["opening_units"] == 5
    assert later["proofs"][0]["closing_units"] == 5
    with pytest.raises(ValidationError, match="not a controlled"):
        create_medicine(store, actor=ACTOR, sku="AMOX", name="Amox", unit="tabs")
        register_extract(store, AuditPeriod(DAY, DAY, sku="AMOX"))


def test_balance_break_and_batch_mismatch_are_typed_findings(store: Store) -> None:
    stocked(store)
    waste(store, -2)
    # Raw tampering: the domain cannot write a broken balance chain.
    store.connection.execute("UPDATE stock_movements SET balance_after = 99 WHERE kind = 'waste'")
    store.connection.commit()
    extract = register_extract(store, PERIOD)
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
    assert witness_audit(store, PERIOD)["failed"] == 0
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
    audit = witness_audit(store, PERIOD)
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
    audit = witness_audit(store, PERIOD)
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
    waste(store, -2)
    waste(store, -1, witness="nurse-c")
    waste(store, -3, reason="expired")
    report = waste_audit(store, PERIOD)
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
        waste(store, -1, reason="spillage")
    # Raw backdating: the domain stamps movements when they happen, so
    # after-hours rows can only be seeded by rewriting created_at.
    store.connection.execute(
        "UPDATE stock_movements SET created_at = ? WHERE kind = 'waste'", (f"{DAY}T02:30:00Z",)
    )
    store.connection.commit()
    report = activity_report(store, PERIOD)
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
    quiet = activity_report(store, AuditPeriod(YESTERDAY, YESTERDAY))
    assert quiet["findings"] == [] and quiet["failed"] == 0


def test_hash_chain_export_verify_and_tamper_detection(store: Store, tmp_path: Path) -> None:
    stocked(store)
    waste(store, -2, reason="=broken vial")
    for fmt in ("json", "csv"):
        out = tmp_path / f"register.{fmt}"
        result = export_register(store, PERIOD, export_format=fmt, out_path=str(out))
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
        sign_off(store, 8, counted_by="mgr")
    with pytest.raises(ValidationError, match="not ended yet"):
        sign_off(store, 8, period_start=DAY, period_end=TOMORROW)
    signoff = sign_off(store, 8)
    assert signoff["book_quantity"] == 10 and signoff["variance_units"] == -2
    assert signoff["variance_cents"] == -2500 and signoff["variance"] == "-25.00"
    assert signoff["unit"] == "vials" and signoff["unit_price"] == "12.50"
    assert signoff["investigation_id"] is not None
    case = get_investigation(store, int(signoff["investigation_id"]))
    assert case["source"] == "signoff" and case["variance_units"] == -2
    with pytest.raises(ConflictError, match="already signed off"):
        sign_off(store, 8)
    # The signed period is closed: every movement path refuses today.
    with pytest.raises(InvalidStateError, match="signed off through"):
        receive(store, "L2", 1)
    with pytest.raises(InvalidStateError, match="closed period"):
        waste(store, -1, reason="spillage")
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
    signoff = sign_off(store, 0, unit_price="1.00", period_end=YESTERDAY, branch="NORTH")
    assert signoff["book_quantity"] == 0 and signoff["variance_units"] == 0
    assert signoff["investigation_id"] is None
    receive(store, "N1", 1, branch="NORTH")
    extract = register_extract(store, AuditPeriod(DAY, DAY, branch="NORTH"))
    assert extract["proofs"] == [proof("NORTH", 0, 5)]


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
        assert store.schema_version == 46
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


def test_audit_input_refusals_are_typed(store: Store, tmp_path: Path) -> None:
    stocked(store)
    count = start_stock_count(store, actor="nurse-a", counted_on=DAY)
    with pytest.raises(InvalidStateError, match="no counted lines"):
        open_investigation(
            store, actor="mgr", sku="KET", stock_count_id=count["id"], note="not counted yet"
        )
    with pytest.raises(NotFoundError, match="stock count 999"):
        open_investigation(store, actor="mgr", sku="KET", stock_count_id=999, note="missing count")
    with pytest.raises(ValidationError, match="limit must be positive"):
        list_investigations(store, limit=0)
    with pytest.raises(ValidationError, match="limit must be positive"):
        list_signoffs(store, limit=0)
    with pytest.raises(ValidationError, match="must not be negative"):
        sign_off(store, -1)
    with pytest.raises(ValidationError, match="must not be before"):
        sign_off(store, 1, period_start=DAY, period_end=YESTERDAY)
    bad = tmp_path / "bad.csv"
    bad.write_text("movement_id,quantity_delta\n1,2\n", encoding="utf-8")
    with pytest.raises(ValidationError, match="missing the branch_code column"):
        verify_register_export(in_path=str(bad), export_format="csv")
    bad.write_text("not a register", encoding="utf-8")
    with pytest.raises(ValidationError, match="missing"):
        verify_register_export(in_path=str(bad), export_format="csv")
    payload = tmp_path / "bad.json"
    payload.write_text('{"entries": [{"movement_id": "x"}]}', encoding="utf-8")
    with pytest.raises(ValidationError, match="malformed register entry"):
        verify_register_export(in_path=str(payload), export_format="json")
    payload.write_text('{"entries": [], "head_hash": "abc"}', encoding="utf-8")
    result = verify_register_export(in_path=str(payload), export_format="json")
    assert result["valid"] is False and result["first_break_movement_id"] == 0
