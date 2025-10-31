"""Typed laboratory result shapes; see ``vetora.results``.

Keys mirror the lab order and result SELECT lists plus the abnormal
list's animal/owner head and the order-with-results composite.
"""

from __future__ import annotations

from typing import TypedDict

from vetora.common import row_converter


class LabOrder(TypedDict):
    id: int
    animal_id: int
    animal_name: str
    owner_id: int
    visit_id: int | None
    test_name: str
    sample_type: str
    priority: str
    status: str
    ordered_by: int
    ordered_by_name: str
    ordered_at: str
    collected_at: str | None
    created_at: str
    result_count: int
    abnormal_count: int


class LabResult(TypedDict):
    id: int
    order_id: int
    analyte: str
    value_text: str
    numeric_value: float | None
    unit: str | None
    reference_low: float | None
    reference_high: float | None
    flag: str
    resulted_by: int
    resulted_at: str
    created_at: str


class LabOrderDetail(TypedDict):
    order: LabOrder
    results: list[LabResult]


class AbnormalResult(TypedDict):
    result_id: int
    order_id: int
    test_name: str
    animal_id: int
    animal_name: str
    owner_name: str
    owner_email: str
    analyte: str
    value_text: str
    numeric_value: float | None
    unit: str | None
    reference_low: float | None
    reference_high: float | None
    flag: str
    resulted_at: str


order_from_row = row_converter(LabOrder)
result_from_row = row_converter(LabResult)
abnormal_from_row = row_converter(AbnormalResult)
