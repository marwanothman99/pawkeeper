"""Typed inventory result shapes; see ``pawkeeper.results``.

Keys mirror the medicine, batch, movement and stock-count SELECT
lists plus the derived shapes presented beside them: a medicine's
``below_reorder_level`` judgement against usable (unexpired) stock
and the branch its totals were scoped to, a count line's ``variance``
(null until counted), and the composite answers the stock commands
present (branch, scoped medicine, the movement(s) that changed it).
Converters present 0/1 flags as booleans; the medicine converter
also derives its two presented keys.
"""

from __future__ import annotations

import sqlite3
from typing import TypedDict, cast

from pawkeeper.common import bool_fields, row_converter
from pawkeeper.money import add_formatted_cents
from pawkeeper.results import AuditedResult, BranchCodeResult, BranchResult, CreatedResult


class Medicine(CreatedResult):
    id: int
    sku: str
    name: str
    unit: str
    controlled: bool
    reorder_level: int
    preferred_supplier_id: int | None
    preferred_supplier_code: str | None
    quantity_on_hand: int
    usable_quantity: int
    below_reorder_level: bool
    branch_code: str | None


class _BatchFields(BranchCodeResult):
    lot: str
    expires_on: str
    quantity_on_hand: int


class MedicineBatch(_BatchFields, CreatedResult):
    id: int
    medicine_id: int
    branch_id: int


class ExpiringBatch(_BatchFields):
    batch_id: int
    sku: str
    name: str


class MovementHistoryEntry(BranchCodeResult, CreatedResult):
    movement_id: int
    lot: str
    kind: str
    quantity_delta: int
    balance_after: int
    reason: str
    actor: str
    witness: str | None
    animal_id: int | None
    visit_id: int | None
    surgery_case_id: int | None


class ControlledRegisterEntry(MovementHistoryEntry):
    sku: str
    name: str


class StockMovement(TypedDict):
    movement_id: int
    batch_id: int
    kind: str
    quantity_delta: int
    balance_after: int


class DispensedMovement(StockMovement):
    lot: str
    expires_on: str


class StockCommandResult(TypedDict, total=False):
    branch_code: str
    medicine: Medicine
    movement: StockMovement
    movements: list[DispensedMovement]


class TransferMovement(TypedDict):
    lot: str
    expires_on: str
    quantity: int
    from_balance_after: int
    to_balance_after: int


class StockTransferResult(TypedDict):
    sku: str
    quantity: int
    from_branch: str
    to_branch: str
    movements: list[TransferMovement]


class StockCount(AuditedResult, BranchResult):
    id: int
    counted_on: str
    status: str
    completed_by: str | None
    completed_at: str | None
    lines: int
    counted_lines: int
    variance_lines: int
    net_variance: int


class StockCountLine(BranchCodeResult):
    id: int
    count_id: int
    batch_id: int
    sku: str
    name: str
    controlled: bool
    lot: str
    expires_on: str
    expected_quantity: int
    counted_quantity: int | None
    variance: int | None


class StockCountCompletion(TypedDict):
    count: StockCount
    adjustments: list[StockMovement]


class ControlledSignoff(BranchResult, CreatedResult):
    id: int
    medicine_id: int
    sku: str
    name: str
    unit: str
    period_start: str
    period_end: str
    counted_quantity: int
    book_quantity: int
    variance_units: int
    unit_price_cents: int
    unit_price: str
    variance_cents: int
    variance: str
    counted_by: str
    signed_by: str


class ControlledSignoffResult(ControlledSignoff):
    investigation_id: int | None


def signoff_from_row(row: sqlite3.Row) -> ControlledSignoff:
    return cast(
        ControlledSignoff,
        add_formatted_cents(dict(row), "unit_price_cents", "variance_cents"),
    )


batch_from_row = row_converter(MedicineBatch)
expiring_from_row = row_converter(ExpiringBatch)
register_from_row = row_converter(ControlledRegisterEntry)
history_from_row = row_converter(MovementHistoryEntry)
count_from_row = row_converter(StockCount)
count_line_from_row = row_converter(StockCountLine, "controlled")


def medicine_from_row(row: sqlite3.Row, branch_code: str | None) -> Medicine:
    result = bool_fields(row, "controlled")
    result["below_reorder_level"] = int(result["usable_quantity"]) <= int(result["reorder_level"])
    result["branch_code"] = branch_code
    return cast(Medicine, result)
