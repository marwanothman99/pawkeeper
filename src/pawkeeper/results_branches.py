"""Typed branch result shapes; see ``pawkeeper.results``.

Keys mirror the branch SELECT list plus the per-branch summary row
and its composite, with the formatted ``revenue`` twin of the stored
cents. The branch converter presents the 0/1 main and rota-enforced
flags as booleans; the summary converter derives the revenue twin.
"""

from __future__ import annotations

import sqlite3
from typing import TypedDict, cast

from pawkeeper.common import bool_fields, row_converter
from pawkeeper.money import format_cents
from pawkeeper.results import CreatedResult


class Branch(CreatedResult):
    id: int
    code: str
    name: str
    address: str | None
    timezone: str
    status: str
    is_main: bool
    rota_enforced: bool
    deactivated_at: str | None


class BranchSummaryRow(TypedDict):
    branch_id: int
    code: str
    name: str
    status: str
    is_main: bool
    rooms: int
    staff: int
    kennels: int
    appointments: int
    completed_appointments: int
    surgery_cases: int
    boarding_stays: int
    stock_units: int
    revenue_cents: int
    revenue: str


# Functional syntax: the summary's period key is the reserved word
# ``from``, exactly as the CLI renders it.
BranchSummary = TypedDict(
    "BranchSummary",
    {
        "from": str | None,
        "to": str | None,
        "branches": list[BranchSummaryRow],
        "unattributed_revenue_cents": int,
        "unattributed_revenue": str,
    },
)


def branch_summary_row_from_row(row: sqlite3.Row) -> BranchSummaryRow:
    result = bool_fields(row, "is_main")
    result["revenue"] = format_cents(int(result["revenue_cents"]))
    return cast(BranchSummaryRow, result)


branch_from_row = row_converter(Branch, "is_main", "rota_enforced")
