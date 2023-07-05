"""Laboratory order workflow and reference-range flagging."""

from __future__ import annotations

import pytest
from tests.conftest import ACTOR

from vetora import lab
from vetora.errors import ConflictError, InvalidStateError
from vetora.store import Store


def glucose(
    store: Store, clinic: dict[str, int], order_id: int, resulted_at: str | None = None
) -> dict[str, object]:
    return lab.add_lab_result(
        store,
        actor=ACTOR,
        order_id=order_id,
        analyte="glucose",
        value="9.1",
        resulted_by=clinic["nurse_id"],
        numeric_value=9.1,
        unit="mmol/L",
        reference_low=3.5,
        reference_high=6.0,
        resulted_at=resulted_at,
    )


def test_lab_workflow_flags_out_of_range_results(store: Store, clinic: dict[str, int]) -> None:
    order = lab.order_lab_test(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        test_name="blood panel",
        sample_type="blood",
        ordered_by=clinic["veterinarian_id"],
        priority="urgent",
        ordered_at="2026-01-05T09:00:00Z",
    )
    with pytest.raises(InvalidStateError, match="collect the sample first"):
        glucose(store, clinic, int(order["id"]))
    lab.collect_lab_sample(
        store, actor=ACTOR, order_id=int(order["id"]), collected_at="2026-01-05T09:30:00Z"
    )
    high = glucose(store, clinic, int(order["id"]), resulted_at="2026-01-05T12:00:00Z")
    assert high["flag"] == "high"
    normal = lab.add_lab_result(
        store,
        actor=ACTOR,
        order_id=int(order["id"]),
        analyte="sodium",
        value="145",
        resulted_by=clinic["nurse_id"],
        numeric_value=145.0,
        unit="mmol/L",
        reference_low=140.0,
        reference_high=150.0,
    )
    assert normal["flag"] == "normal"
    with pytest.raises(ConflictError, match="already has a result"):
        lab.add_lab_result(
            store,
            actor=ACTOR,
            order_id=int(order["id"]),
            analyte="glucose",
            value="8.0",
            resulted_by=clinic["nurse_id"],
        )
    detail = lab.lab_order_detail(store, int(order["id"]))
    assert detail["order"]["status"] == "resulted"
    assert detail["order"]["abnormal_count"] == 1
    abnormal = lab.abnormal_results(store)
    assert [(row["analyte"], row["flag"]) for row in abnormal] == [("glucose", "high")]
    assert abnormal[0]["owner_email"] == "ada@example.com"
    with pytest.raises(InvalidStateError, match="it is final"):
        lab.cancel_lab_order(store, actor=ACTOR, order_id=int(order["id"]))


def test_urgent_orders_list_first(store: Store, clinic: dict[str, int]) -> None:
    routine = lab.order_lab_test(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        test_name="urinalysis",
        sample_type="urine",
        ordered_by=clinic["veterinarian_id"],
        ordered_at="2026-01-05T08:00:00Z",
    )
    urgent = lab.order_lab_test(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        test_name="blood gas",
        sample_type="blood",
        ordered_by=clinic["veterinarian_id"],
        priority="urgent",
        ordered_at="2026-01-05T10:00:00Z",
    )
    assert [row["id"] for row in lab.list_lab_orders(store)] == [urgent["id"], routine["id"]]
