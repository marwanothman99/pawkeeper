"""Procurement: suppliers, purchase orders, receipt, reorder, generate."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    ACTOR,
    assert_export_only,
    database_at_schema,
    ok_json_as,
    raw_sql,
    run_cli_as,
    table_names,
)
from vetora.audit import list_audit_log
from vetora.branches import create_branch, deactivate_branch
from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from vetora.health import health_report
from vetora.inventory import create_medicine, get_medicine
from vetora.procurement import (
    add_purchase_order_line,
    approve_purchase_order,
    cancel_purchase_order,
    create_purchase_order,
    get_purchase_order,
    list_purchase_orders,
    remove_purchase_order_line,
    submit_purchase_order,
)
from vetora.procurement_receipt import (
    generate_purchase_order,
    receive_purchase_order,
    reorder_report,
)
from vetora.procurement_suppliers import (
    create_supplier,
    deactivate_supplier,
    get_supplier,
    list_suppliers,
    set_medicine_supplier,
)
from vetora.stock import receive_stock
from vetora.stock_ledger import list_batches, movement_history
from vetora.store import Store
from vetora.transfer import export_entity
from vetora.transfer_import import import_entity
from vetora.validation import utc_today

FUTURE = "2099-12-01"


def supplier(store: Store, code: str = "ACME", **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "code": code,
        "name": f"{code} Ltd",
        "lead_time_days": 3,
        **overrides,
    }
    return create_supplier(store, **values)


def medicine(
    store: Store,
    sku: str = "AMOX",
    *,
    reorder_level: int = 10,
    controlled: bool = False,
    preferred: str | None = None,
) -> dict[str, Any]:
    created = create_medicine(
        store,
        actor=ACTOR,
        sku=sku,
        name=f"{sku} medicine",
        unit="tablets",
        reorder_level=reorder_level,
        controlled=controlled,
    )
    if preferred is not None:
        created = set_medicine_supplier(store, actor=ACTOR, sku=sku, supplier=preferred)
    return created


def draft(
    store: Store,
    *,
    actor: str = "alice",
    lines: tuple[tuple[str, int, str], ...] = (("AMOX", 20, "1.25"),),
    **overrides: Any,
) -> dict[str, Any]:
    values: dict[str, Any] = {"actor": actor, "supplier": "ACME", **overrides}
    order = create_purchase_order(store, **values)
    for sku, quantity, unit_cost in lines:
        order = add_purchase_order_line(
            store,
            actor=actor,
            order_id=order["id"],
            sku=sku,
            quantity=quantity,
            unit_cost=unit_cost,
        )
    return order


def approved(store: Store, **kwargs: Any) -> dict[str, Any]:
    order = draft(store, **kwargs)
    submit_purchase_order(store, actor="bob", order_id=order["id"])
    return approve_purchase_order(store, actor="carol", order_id=order["id"])


def receive(store: Store, order_id: int, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": "nurse",
        "order_id": order_id,
        "sku": "AMOX",
        "lot": "L1",
        "expires_on": FUTURE,
        "quantity": 20,
        **overrides,
    }
    return receive_purchase_order(store, **values)


def test_supplier_lifecycle_and_validation(store: Store) -> None:
    created = supplier(store, "acme", email="Orders@Acme.example", phone="+44 20 7946 0000")
    assert created["code"] == "ACME" and created["active"] is True
    assert created["email"] == "orders@acme.example" and created["lead_time_days"] == 3
    with pytest.raises(ConflictError, match="already exists"):
        supplier(store)
    for overrides, match in [
        ({"code": "bad code!"}, "supplier code"),
        ({"code": "OK2", "email": "nope"}, "not a valid email"),
        ({"code": "OK3", "phone": "call me"}, "not a valid phone"),
        ({"code": "OK4", "lead_time_days": 366}, "between 0 and 365"),
        ({"code": "OK5", "lead_time_days": -1}, "between 0 and 365"),
        ({"code": "OK6", "name": " "}, "must not be blank"),
    ]:
        with pytest.raises(ValidationError, match=match):
            supplier(store, **overrides)
    with pytest.raises(NotFoundError, match="does not exist"):
        get_supplier(store, "NOPE")
    supplier(store, "BETA", lead_time_days=0)
    assert [row["code"] for row in list_suppliers(store)] == ["ACME", "BETA"]
    assert deactivate_supplier(store, actor=ACTOR, code="beta")["active"] is False
    assert [row["code"] for row in list_suppliers(store, active_only=True)] == ["ACME"]
    with pytest.raises(InvalidStateError, match="already inactive"):
        deactivate_supplier(store, actor=ACTOR, code="BETA")
    with pytest.raises(ValidationError, match="actor"):
        create_supplier(store, actor=" ", code="GAMMA", name="Gamma")


def test_supplier_deactivation_blocked_by_open_order(store: Store) -> None:
    supplier(store)
    medicine(store)
    order = draft(store)
    with pytest.raises(InvalidStateError, match="1 open purchase order"):
        deactivate_supplier(store, actor=ACTOR, code="ACME")
    cancel_purchase_order(store, actor=ACTOR, order_id=order["id"], reason="changed mind")
    assert deactivate_supplier(store, actor=ACTOR, code="ACME")["active"] is False
    with pytest.raises(InvalidStateError, match="inactive"):
        create_purchase_order(store, actor=ACTOR, supplier="ACME")


def test_medicine_preferred_supplier_set_and_clear(store: Store) -> None:
    supplier(store)
    supplier(store, "BETA")
    deactivate_supplier(store, actor=ACTOR, code="BETA")
    medicine(store)
    linked = set_medicine_supplier(store, actor=ACTOR, sku="amox", supplier="acme")
    assert linked["preferred_supplier_code"] == "ACME"
    assert linked["preferred_supplier_id"] == get_supplier(store, "ACME")["id"]
    cleared = set_medicine_supplier(store, actor=ACTOR, sku="AMOX", clear=True)
    assert cleared["preferred_supplier_id"] is None
    assert cleared["preferred_supplier_code"] is None
    with pytest.raises(ValidationError, match="exactly one"):
        set_medicine_supplier(store, actor=ACTOR, sku="AMOX")
    with pytest.raises(ValidationError, match="exactly one"):
        set_medicine_supplier(store, actor=ACTOR, sku="AMOX", supplier="ACME", clear=True)
    with pytest.raises(InvalidStateError, match="inactive"):
        set_medicine_supplier(store, actor=ACTOR, sku="AMOX", supplier="BETA")
    with pytest.raises(NotFoundError, match="does not exist"):
        set_medicine_supplier(store, actor=ACTOR, sku="NOPE", supplier="ACME")


def test_draft_lines_totals_and_draft_only_editing(store: Store) -> None:
    supplier(store)
    medicine(store)
    medicine(store, "BAND", reorder_level=0)
    order = create_purchase_order(
        store, actor="alice", supplier="ACME", expected_on="2099-01-10", notes="weekly"
    )
    assert order["status"] == "draft" and order["total_cents"] == 0 and order["lines"] == []
    order = add_purchase_order_line(
        store, actor="alice", order_id=order["id"], sku="AMOX", quantity=20, unit_cost="1.25"
    )
    order = add_purchase_order_line(
        store, actor="alice", order_id=order["id"], sku="BAND", quantity=4, unit_cost="0.50"
    )
    assert order["total_cents"] == 2700 and order["total"] == "27.00"
    assert order["quantity_ordered"] == 24 and order["outstanding_cents"] == 2700
    assert [line["sku"] for line in order["lines"]] == ["AMOX", "BAND"]
    with pytest.raises(ConflictError, match="already has a line"):
        add_purchase_order_line(
            store, actor="alice", order_id=order["id"], sku="AMOX", quantity=1, unit_cost="1.00"
        )
    for quantity, unit_cost, match in [
        (0, "1.00", "between 1 and 1000000"),
        (1_000_001, "1.00", "between 1 and 1000000"),
        (1, "0.00", "unit cost cents"),
        (1, "-1.00", "unit cost cents"),
        (1, "1.234", "at most two places"),
    ]:
        with pytest.raises(ValidationError, match=match):
            add_purchase_order_line(
                store,
                actor="alice",
                order_id=order["id"],
                sku="BAND",
                quantity=quantity,
                unit_cost=unit_cost,
            )
    order = remove_purchase_order_line(store, actor="alice", order_id=order["id"], sku="BAND")
    assert order["total_cents"] == 2500 and len(order["lines"]) == 1
    with pytest.raises(NotFoundError, match="has no line"):
        remove_purchase_order_line(store, actor="alice", order_id=order["id"], sku="BAND")
    submit_purchase_order(store, actor="bob", order_id=order["id"])
    with pytest.raises(InvalidStateError, match="only be added in draft"):
        add_purchase_order_line(
            store, actor="alice", order_id=order["id"], sku="BAND", quantity=1, unit_cost="1.00"
        )
    with pytest.raises(InvalidStateError, match="only be removed in draft"):
        remove_purchase_order_line(store, actor="alice", order_id=order["id"], sku="AMOX")


def test_create_order_validation(store: Store) -> None:
    supplier(store)
    create_branch(store, actor=ACTOR, code="NORTH", name="Northgate")
    deactivate_branch(store, actor=ACTOR, ref="NORTH")
    with pytest.raises(InvalidStateError, match="branch NORTH is inactive"):
        create_purchase_order(store, actor=ACTOR, supplier="ACME", branch="NORTH")
    with pytest.raises(ValidationError, match="must not be in the past"):
        create_purchase_order(store, actor=ACTOR, supplier="ACME", expected_on="2020-01-01")
    with pytest.raises(ValidationError, match="not an ISO date"):
        create_purchase_order(store, actor=ACTOR, supplier="ACME", expected_on="soon")
    with pytest.raises(NotFoundError, match="supplier NOPE"):
        create_purchase_order(store, actor=ACTOR, supplier="NOPE")
    with pytest.raises(NotFoundError, match="purchase order 999"):
        get_purchase_order(store, 999)
    with pytest.raises(ValidationError, match="positive id"):
        get_purchase_order(store, 0)


def test_submit_approve_segregation_and_listing(store: Store) -> None:
    supplier(store)
    medicine(store)
    empty = create_purchase_order(store, actor="alice", supplier="ACME")
    with pytest.raises(InvalidStateError, match="has no lines"):
        submit_purchase_order(store, actor="alice", order_id=empty["id"])
    with pytest.raises(InvalidStateError, match="cannot become approved"):
        approve_purchase_order(store, actor="carol", order_id=empty["id"])
    order = draft(store)
    submitted = submit_purchase_order(store, actor="bob", order_id=order["id"])
    assert submitted["submitted_by"] == "bob" and submitted["submitted_at"] is not None
    with pytest.raises(InvalidStateError, match="cannot become submitted"):
        submit_purchase_order(store, actor="bob", order_id=order["id"])
    for actor in ("alice", "bob"):
        with pytest.raises(InvalidStateError, match="approver must differ"):
            approve_purchase_order(store, actor=actor, order_id=order["id"])
    approved_order = approve_purchase_order(store, actor="carol", order_id=order["id"])
    assert approved_order["status"] == "approved" and approved_order["approved_by"] == "carol"
    listed = list_purchase_orders(store, status="approved", supplier="ACME", branch="MAIN")
    assert [row["id"] for row in listed] == [order["id"]]
    assert list_purchase_orders(store, status="draft")[0]["id"] == empty["id"]
    with pytest.raises(ValidationError, match="status must be one of"):
        list_purchase_orders(store, status="pending")
    with pytest.raises(ValidationError, match="limit must be positive"):
        list_purchase_orders(store, limit=0)
    actions = [
        row["action"]
        for row in list_audit_log(store, entity="purchase_order", entity_id=order["id"])
    ]
    assert actions == ["status", "status", "add_line", "create"]


def test_cancel_rules(store: Store) -> None:
    supplier(store)
    medicine(store)
    for stage in ("draft", "submitted", "approved"):
        order = draft(store)
        if stage != "draft":
            submit_purchase_order(store, actor="bob", order_id=order["id"])
        if stage == "approved":
            approve_purchase_order(store, actor="carol", order_id=order["id"])
        cancelled = cancel_purchase_order(
            store, actor=ACTOR, order_id=order["id"], reason="no longer needed"
        )
        assert cancelled["status"] == "cancelled"
        with pytest.raises(InvalidStateError, match="cannot become cancelled"):
            cancel_purchase_order(store, actor=ACTOR, order_id=order["id"])
    order = approved(store)
    receive(store, order["id"], quantity=5)
    with pytest.raises(InvalidStateError, match="partially_received and cannot become cancelled"):
        cancel_purchase_order(store, actor=ACTOR, order_id=order["id"])
    receive(store, order["id"], quantity=15)
    with pytest.raises(InvalidStateError, match="received and cannot become cancelled"):
        cancel_purchase_order(store, actor=ACTOR, order_id=order["id"])


def test_receive_partial_full_batch_and_movement(store: Store) -> None:
    supplier(store)
    medicine(store)
    medicine(store, "BAND", reorder_level=0)
    order = approved(store, lines=(("AMOX", 20, "1.25"), ("BAND", 4, "0.50")))
    with pytest.raises(InvalidStateError, match="only an approved order"):
        receive(store, draft(store)["id"], quantity=1)
    partial = receive(store, order["id"], quantity=5)
    assert partial["status"] == "partially_received"
    assert partial["received_cents"] == 625 and partial["received"] == "6.25"
    assert partial["receipt"]["lot"] == "L1" and partial["receipt"]["balance_after"] == 5
    batches = list_batches(store, sku="AMOX")
    assert [(b["lot"], b["quantity_on_hand"], b["branch_code"]) for b in batches] == [
        ("L1", 5, "MAIN")
    ]
    history = movement_history(store, sku="AMOX")
    assert history[0]["kind"] == "receive" and history[0]["quantity_delta"] == 5
    assert "purchase order" in history[0]["reason"]
    still_partial = receive(store, order["id"], quantity=15)
    assert still_partial["status"] == "partially_received"
    assert still_partial["receipt"]["balance_after"] == 20
    done = receive(store, order["id"], sku="BAND", lot="B1", quantity=4)
    assert done["status"] == "received" and done["outstanding_cents"] == 0
    assert get_medicine(store, "AMOX")["quantity_on_hand"] == 20
    with pytest.raises(InvalidStateError, match="only an approved order"):
        receive(store, order["id"], quantity=1)


def test_receive_refusals_write_nothing(store: Store) -> None:
    supplier(store)
    medicine(store)
    medicine(store, "BAND", reorder_level=0)
    order = approved(store)
    with pytest.raises(InvalidStateError, match="over-receive"):
        receive(store, order["id"], quantity=21)
    with pytest.raises(ValidationError, match="expired or expires today"):
        receive(store, order["id"], expires_on="2020-01-01", quantity=1)
    with pytest.raises(ValidationError, match="expired or expires today"):
        receive(store, order["id"], expires_on=utc_today().isoformat(), quantity=1)
    with pytest.raises(NotFoundError, match="has no line for BAND"):
        receive(store, order["id"], sku="BAND", quantity=1)
    with pytest.raises(ValidationError, match="between 1 and 1000000"):
        receive(store, order["id"], quantity=0)
    assert list_batches(store, sku="AMOX") == []
    assert movement_history(store, sku="AMOX") == []
    unchanged = get_purchase_order(store, order["id"])
    assert unchanged["status"] == "approved" and unchanged["quantity_received"] == 0
    receive_stock(store, actor=ACTOR, sku="AMOX", lot="L1", expires_on="2098-01-01", quantity=2)
    with pytest.raises(ValidationError, match="already exists with expiry 2098-01-01"):
        receive(store, order["id"], quantity=1)
    assert get_purchase_order(store, order["id"])["quantity_received"] == 0


def test_receive_controlled_needs_witness(store: Store) -> None:
    supplier(store)
    medicine(store, "MORPH", controlled=True)
    order = approved(store, lines=(("MORPH", 10, "3.00"),))
    with pytest.raises(ValidationError, match="witness is required"):
        receive(store, order["id"], sku="MORPH", quantity=10)
    with pytest.raises(ValidationError, match="witness must differ"):
        receive(store, order["id"], sku="MORPH", quantity=10, witness="nurse")
    done = receive(store, order["id"], sku="MORPH", quantity=10, witness="vet")
    assert done["status"] == "received"
    assert movement_history(store, sku="MORPH")[0]["witness"] == "vet"


def test_reorder_math_netting_and_branch_scope(store: Store) -> None:
    supplier(store)
    medicine(store, preferred="ACME")
    medicine(store, "BAND", reorder_level=4)
    medicine(store, "FULL", reorder_level=5, preferred="ACME")
    medicine(store, "NONE", reorder_level=0, preferred="ACME")
    receive_stock(store, actor=ACTOR, sku="AMOX", lot="L0", expires_on=FUTURE, quantity=6)
    receive_stock(store, actor=ACTOR, sku="FULL", lot="F0", expires_on=FUTURE, quantity=9)
    # Expired stock is not usable, so it must not lift AMOX off the report.
    raw_sql(
        store,
        "INSERT INTO medicine_batches (medicine_id, branch_id, lot, expires_on,"
        " quantity_on_hand, created_at) VALUES (1, 1, 'OLD', '2020-01-01', 50, '2020-01-01')",
    )
    rows = {row["sku"]: row for row in reorder_report(store, branch="MAIN")}
    assert set(rows) == {"AMOX", "BAND"}
    assert rows["AMOX"]["quantity_on_hand"] == 6
    assert rows["AMOX"]["suggested_quantity"] == 14
    assert rows["AMOX"]["preferred_supplier_code"] == "ACME"
    assert rows["AMOX"]["lead_time_days"] == 3
    assert rows["BAND"]["preferred_supplier_code"] is None
    assert rows["BAND"]["suggested_quantity"] == 8
    assert [row["sku"] for row in reorder_report(store, supplier="ACME")] == ["AMOX"]
    draft(store, lines=(("AMOX", 10, "1.25"),))
    netted = {row["sku"]: row for row in reorder_report(store, branch="MAIN")}
    assert netted["AMOX"]["on_order_quantity"] == 10
    assert netted["AMOX"]["suggested_quantity"] == 4
    create_branch(store, actor=ACTOR, code="NORTH", name="Northgate")
    north = {row["sku"]: row for row in reorder_report(store, branch="NORTH")}
    assert north["AMOX"]["quantity_on_hand"] == 0
    assert north["AMOX"]["on_order_quantity"] == 0
    assert north["AMOX"]["suggested_quantity"] == 20
    every = reorder_report(store)
    assert {row["branch_code"] for row in every} == {"MAIN", "NORTH"}


def test_generate_draft_from_reorder(store: Store) -> None:
    supplier(store)
    medicine(store, preferred="ACME")
    medicine(store, "BAND", reorder_level=4, preferred="ACME")
    medicine(store, "OTHER", reorder_level=4)
    receive_stock(store, actor=ACTOR, sku="AMOX", lot="L0", expires_on=FUTURE, quantity=6)
    order = generate_purchase_order(store, actor="alice", supplier="ACME", unit_cost="2.00")
    assert order["status"] == "draft" and order["branch_code"] == "MAIN"
    assert order["expected_on"] == (utc_today() + timedelta(days=3)).isoformat()
    assert [(line["sku"], line["quantity_ordered"]) for line in order["lines"]] == [
        ("AMOX", 14),
        ("BAND", 8),
    ]
    assert order["total_cents"] == 4400
    with pytest.raises(InvalidStateError, match="nothing to reorder"):
        generate_purchase_order(store, actor="alice", supplier="ACME", unit_cost="2.00")
    supplier(store, "BETA")
    with pytest.raises(InvalidStateError, match="nothing to reorder from BETA"):
        generate_purchase_order(store, actor="alice", supplier="BETA", unit_cost="2.00")
    deactivate_supplier(store, actor=ACTOR, code="BETA")
    with pytest.raises(InvalidStateError, match="inactive"):
        generate_purchase_order(store, actor="alice", supplier="BETA", unit_cost="2.00")
    create_branch(store, actor=ACTOR, code="NORTH", name="Northgate")
    with pytest.raises(ValidationError, match="at most two places"):
        generate_purchase_order(
            store, actor="alice", supplier="ACME", unit_cost="1.234", branch="NORTH"
        )
    assert list_purchase_orders(store, branch="NORTH") == []
    north = generate_purchase_order(
        store,
        actor="alice",
        supplier="ACME",
        unit_cost="1.00",
        branch="NORTH",
        expected_on="2099-02-01",
        notes="north restock",
    )
    assert north["expected_on"] == "2099-02-01" and north["notes"] == "north restock"
    assert north["quantity_ordered"] == 28


def test_branch_deactivation_blocked_by_open_order(store: Store) -> None:
    supplier(store)
    medicine(store)
    create_branch(store, actor=ACTOR, code="NORTH", name="Northgate")
    order = draft(store, branch="NORTH")
    with pytest.raises(InvalidStateError, match="1 open purchase order"):
        deactivate_branch(store, actor=ACTOR, ref="NORTH")
    cancel_purchase_order(store, actor=ACTOR, order_id=order["id"])
    assert deactivate_branch(store, actor=ACTOR, ref="NORTH")["status"] == "inactive"


def test_health_transfer_and_upgrade(store: Store, tmp_path: Path) -> None:
    supplier(store)
    medicine(store, preferred="ACME")
    approved(store)
    counts = health_report(store)["counts"]
    assert counts["suppliers"] == 1
    assert counts["purchase_orders"] == 1 and counts["purchase_order_lines"] == 1
    out = tmp_path / "suppliers.json"
    exported = export_entity(store, entity="suppliers", export_format="json", out_path=str(out))
    assert exported["rows"] == 1
    assert json.loads(out.read_text(encoding="utf-8"))[0]["code"] == "ACME"
    incoming = tmp_path / "incoming.json"
    incoming.write_text(
        json.dumps(
            [
                {
                    "code": "BETA",
                    "name": "Beta Vet",
                    "email": "b@beta.example",
                    "lead_time_days": 5,
                    "active": True,
                }
            ]
        ),
        encoding="utf-8",
    )
    imported = import_entity(
        store, actor=ACTOR, entity="suppliers", import_format="json", in_path=str(incoming)
    )
    assert imported["imported"] == 1 and imported["failed"] == 0
    assert get_supplier(store, "BETA")["lead_time_days"] == 5
    assert_export_only(store, tmp_path, ("purchase_orders", "purchase_order_lines"))
    path = tmp_path / "old.db"
    database_at_schema(path, 24).close()
    with Store(path) as upgraded:
        assert upgraded.schema_version == 25
        tables = {"suppliers", "purchase_orders", "purchase_order_lines"}
        assert tables <= table_names(upgraded)
        columns = {row[1] for row in upgraded.connection.execute("PRAGMA table_info(medicines)")}
        assert "preferred_supplier_id" in columns
        assert health_report(upgraded)["counts"]["purchase_orders"] == 0


def test_procurement_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    assert run_cli_as(db, ACTOR, "init") == 0
    capsys.readouterr()
    made = ok_json_as(
        db,
        "mgr",
        capsys,
        "supplier",
        "add",
        "--code",
        "ACME",
        "--name",
        "Acme Vet",
        "--lead-time-days",
        "2",
    )
    assert isinstance(made, dict) and made["code"] == "ACME"
    ok_json_as(
        db,
        "mgr",
        capsys,
        "medicine",
        "add",
        "--sku",
        "AMOX",
        "--name",
        "Amoxicillin",
        "--unit",
        "tablets",
        "--reorder-level",
        "5",
    )
    linked = ok_json_as(
        db, "mgr", capsys, "medicine", "set-supplier", "--sku", "AMOX", "--supplier", "ACME"
    )
    assert isinstance(linked, dict) and linked["preferred_supplier_code"] == "ACME"
    reorder = ok_json_as(db, ACTOR, capsys, "purchase-order", "reorder")
    assert isinstance(reorder, list) and reorder[0]["suggested_quantity"] == 10
    order = ok_json_as(
        db,
        "alice",
        capsys,
        "purchase-order",
        "generate",
        "--supplier",
        "ACME",
        "--unit-cost",
        "1.50",
    )
    assert isinstance(order, dict) and order["status"] == "draft" and order["total"] == "15.00"
    ok_json_as(db, "bob", capsys, "purchase-order", "submit", "1")
    assert run_cli_as(db, "alice", "purchase-order", "approve", "1") == 1
    assert "approver must differ" in capsys.readouterr().err
    ok_json_as(db, "carol", capsys, "purchase-order", "approve", "1")
    over = run_cli_as(
        db,
        "nurse",
        "purchase-order",
        "receive",
        "1",
        "--sku",
        "AMOX",
        "--lot",
        "L1",
        "--expires-on",
        FUTURE,
        "--quantity",
        "11",
    )
    assert over == 1
    capsys.readouterr()
    received = ok_json_as(
        db,
        "nurse",
        capsys,
        "purchase-order",
        "receive",
        "1",
        "--sku",
        "AMOX",
        "--lot",
        "L1",
        "--expires-on",
        FUTURE,
        "--quantity",
        "10",
    )
    assert isinstance(received, dict) and received["status"] == "received"
    shown = ok_json_as(db, ACTOR, capsys, "purchase-order", "show", "1")
    assert isinstance(shown, dict) and shown["lines"][0]["quantity_received"] == 10
    listed = ok_json_as(db, ACTOR, capsys, "purchase-order", "list", "--status", "received")
    assert isinstance(listed, list) and len(listed) == 1
    suppliers = ok_json_as(db, ACTOR, capsys, "supplier", "list", "--active-only")
    assert isinstance(suppliers, list) and suppliers[0]["code"] == "ACME"
    cleared = ok_json_as(db, "mgr", capsys, "medicine", "set-supplier", "--sku", "AMOX", "--clear")
    assert isinstance(cleared, dict) and cleared["preferred_supplier_id"] is None
    assert run_cli_as(db, ACTOR, "purchase-order", "show", "999") == 1
    capsys.readouterr()
    bad_cost = run_cli_as(
        db, "alice", "purchase-order", "create", "--supplier", "ACME", "--expected-on", "2020-01-01"
    )
    assert bad_cost == 2
    capsys.readouterr()
    manual = ok_json_as(db, "alice", capsys, "purchase-order", "create", "--supplier", "ACME")
    assert isinstance(manual, dict) and manual["id"] == 2
    ok_json_as(
        db,
        "alice",
        capsys,
        "purchase-order",
        "add-line",
        "2",
        "--sku",
        "AMOX",
        "--quantity",
        "3",
        "--unit-cost",
        "1.00",
    )
    ok_json_as(db, "alice", capsys, "purchase-order", "remove-line", "2", "--sku", "AMOX")
    cancelled = ok_json_as(
        db, "mgr", capsys, "purchase-order", "cancel", "2", "--reason", "duplicate"
    )
    assert isinstance(cancelled, dict) and cancelled["status"] == "cancelled"
    gone = ok_json_as(db, "mgr", capsys, "supplier", "deactivate", "ACME")
    assert isinstance(gone, dict) and gone["active"] is False
