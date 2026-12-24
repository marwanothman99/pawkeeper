"""Stock counts, reconciliation and the audit query."""

from __future__ import annotations

import pytest

from pawkeeper.audit import list_audit_log
from pawkeeper.errors import InvalidStateError
from pawkeeper.inventory import create_medicine, get_medicine
from pawkeeper.results_inventory import StockCount, StockCountLine, StockMovement
from pawkeeper.stock import receive_stock
from pawkeeper.stock_counts import (
    cancel_stock_count,
    complete_stock_count,
    record_counted_quantity,
    start_stock_count,
    stock_count_lines,
)
from pawkeeper.stock_ledger import movement_history
from pawkeeper.store import Store
from tests.conftest import ACTOR


def stocked(store: Store) -> None:
    create_medicine(store, actor=ACTOR, sku="AMOX", name="Amoxicillin", unit="tablets")
    receive_stock(store, actor=ACTOR, sku="AMOX", lot="L1", expires_on="2027-06-01", quantity=50)
    receive_stock(store, actor=ACTOR, sku="AMOX", lot="L2", expires_on="2027-09-01", quantity=20)


def test_count_reconciles_variances_through_the_ledger(store: Store) -> None:
    stocked(store)
    count = start_stock_count(store, actor=ACTOR, counted_on="2026-01-31")
    assert count["lines"] == 2
    assert set(count) == set(StockCount.__annotations__)
    with pytest.raises(InvalidStateError, match="still open"):
        start_stock_count(store, actor=ACTOR, counted_on="2026-02-01")
    record_counted_quantity(
        store, actor=ACTOR, count_id=int(count["id"]), sku="AMOX", lot="L1", quantity=47
    )
    with pytest.raises(InvalidStateError, match="not counted yet"):
        complete_stock_count(store, actor=ACTOR, count_id=int(count["id"]))
    record_counted_quantity(
        store, actor=ACTOR, count_id=int(count["id"]), sku="AMOX", lot="L2", quantity=20
    )
    lines = stock_count_lines(store, count_id=int(count["id"]))
    assert [(line["lot"], line["variance"]) for line in lines] == [("L1", -3), ("L2", 0)]
    assert set(lines[0]) == set(StockCountLine.__annotations__)
    result = complete_stock_count(store, actor=ACTOR, count_id=int(count["id"]))
    assert result["count"]["status"] == "completed"
    assert len(result["adjustments"]) == 1
    assert set(result["adjustments"][0]) == set(StockMovement.__annotations__)
    assert get_medicine(store, "AMOX")["quantity_on_hand"] == 67
    history = movement_history(store, sku="AMOX")
    assert history[0]["kind"] == "adjust"
    assert "stock count" in history[0]["reason"]


def test_cancelled_count_changes_nothing(store: Store) -> None:
    stocked(store)
    count = start_stock_count(store, actor=ACTOR, counted_on="2026-01-31")
    cancelled = cancel_stock_count(store, actor=ACTOR, count_id=int(count["id"]))
    assert cancelled["status"] == "cancelled"
    assert get_medicine(store, "AMOX")["quantity_on_hand"] == 70


def test_audit_log_filters(store: Store, clinic: dict[str, int]) -> None:
    entries = list_audit_log(store, actor=ACTOR, entity="owner")
    assert len(entries) == 1
    assert entries[0]["entity_id"] == clinic["owner_id"]
    assert list_audit_log(store, entity="invoice") == []
    everything = list_audit_log(store)
    assert [entry["id"] for entry in everything] == sorted(
        (entry["id"] for entry in everything), reverse=True
    )
