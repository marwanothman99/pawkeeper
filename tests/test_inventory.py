import pytest

from pawkeeper.errors import InvalidStateError, ValidationError
from pawkeeper.inventory import create_medicine, get_medicine, list_medicines
from pawkeeper.results_inventory import (
    DispensedMovement,
    ExpiringBatch,
    Medicine,
    MedicineBatch,
    MovementHistoryEntry,
)
from pawkeeper.stock import adjust_stock, dispense, receive_stock
from pawkeeper.stock_ledger import (
    controlled_register,
    expiring_batches,
    list_batches,
    movement_history,
)
from pawkeeper.store import Store
from tests.conftest import ACTOR


def stocked(store: Store) -> None:
    create_medicine(
        store, actor=ACTOR, sku="AMOX", name="Amoxicillin", unit="tablets", reorder_level=10
    )
    receive_stock(store, actor=ACTOR, sku="AMOX", lot="L2", expires_on="2028-06-01", quantity=50)
    receive_stock(store, actor=ACTOR, sku="AMOX", lot="L1", expires_on="2027-12-01", quantity=20)


def test_fefo_dispense_and_balances(store: Store, clinic: dict[str, int]) -> None:
    stocked(store)
    result = dispense(
        store,
        actor=ACTOR,
        sku="AMOX",
        quantity=25,
        animal_id=clinic["animal_id"],
        on_date="2026-06-01",
    )
    # Earliest expiry first: all 20 of L1, then 5 of L2.
    assert [(m["lot"], -m["quantity_delta"]) for m in result["movements"]] == [
        ("L1", 20),
        ("L2", 5),
    ]
    assert result["medicine"]["quantity_on_hand"] == 45
    assert set(result["medicine"]) == set(Medicine.__annotations__)
    assert set(result["movements"][0]) == set(DispensedMovement.__annotations__)
    assert set(list_batches(store, sku="AMOX")[0]) == set(MedicineBatch.__annotations__)
    assert set(movement_history(store, sku="AMOX")[0]) == set(MovementHistoryEntry.__annotations__)
    batches = {b["lot"]: b["quantity_on_hand"] for b in list_batches(store, sku="AMOX")}
    assert batches == {"L1": 0, "L2": 45}
    assert [m["kind"] for m in movement_history(store, sku="AMOX")][:2] == ["dispense", "dispense"]


def test_dispense_refuses_expired_and_short_stock(store: Store, clinic: dict[str, int]) -> None:
    stocked(store)
    # On 2028-01-01 L1 is expired, so only L2's 50 are usable.
    with pytest.raises(InvalidStateError, match="only 50 usable"):
        dispense(
            store,
            actor=ACTOR,
            sku="AMOX",
            quantity=60,
            animal_id=clinic["animal_id"],
            on_date="2028-01-01",
        )
    assert get_medicine(store, "AMOX")["quantity_on_hand"] == 70
    expiring = expiring_batches(store, within_days=30, on_date="2027-11-15")
    assert [row["lot"] for row in expiring] == ["L1"]
    assert set(expiring[0]) == set(ExpiringBatch.__annotations__)
    with pytest.raises(ValidationError, match="already expired"):
        receive_stock(store, actor=ACTOR, sku="AMOX", lot="L0", expires_on="2020-01-01", quantity=5)


def test_controlled_medicine_needs_witness(store: Store, clinic: dict[str, int]) -> None:
    create_medicine(store, actor=ACTOR, sku="MORPH", name="Morphine", unit="ml", controlled=True)
    morph = {
        "actor": ACTOR,
        "sku": "MORPH",
        "lot": "M1",
        "expires_on": "2027-01-01",
        "quantity": 10,
    }
    with pytest.raises(ValidationError, match="witness"):
        receive_stock(store, **morph)  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="differ"):
        receive_stock(store, **morph, witness=ACTOR)  # type: ignore[arg-type]
    receive_stock(store, **morph, witness="nurse")  # type: ignore[arg-type]
    dispense(
        store,
        actor=ACTOR,
        sku="MORPH",
        quantity=3,
        animal_id=clinic["animal_id"],
        witness="nurse",
        on_date="2026-06-01",
    )
    register = controlled_register(store)
    assert [(row["kind"], row["quantity_delta"], row["balance_after"]) for row in register] == [
        ("receive", 10, 10),
        ("dispense", -3, 7),
    ]
    assert all(row["witness"] == "nurse" for row in register)


def test_adjust_waste_return_and_low_stock(store: Store, clinic: dict[str, int]) -> None:
    stocked(store)
    adjust_stock(store, actor=ACTOR, sku="AMOX", lot="L1", delta=-2, kind="waste", reason="dropped")
    adjust_stock(
        store,
        actor=ACTOR,
        sku="AMOX",
        lot="L1",
        delta=1,
        kind="return",
        reason="owner returned unopened",
    )
    with pytest.raises(ValidationError, match="negative"):
        adjust_stock(
            store, actor=ACTOR, sku="AMOX", lot="L1", delta=1, kind="waste", reason="wrong sign"
        )
    with pytest.raises(InvalidStateError, match="below zero"):
        adjust_stock(
            store,
            actor=ACTOR,
            sku="AMOX",
            lot="L1",
            delta=-999,
            kind="adjust",
            reason="count correction",
        )
    assert list_medicines(store, low_stock_only=True) == []
    dispense(
        store,
        actor=ACTOR,
        sku="AMOX",
        quantity=65,
        animal_id=clinic["animal_id"],
        on_date="2026-06-01",
    )
    low = list_medicines(store, low_stock_only=True)
    assert [item["sku"] for item in low] == ["AMOX"]
    assert low[0]["below_reorder_level"] is True
