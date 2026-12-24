"""Typed procurement result shapes; see ``pawkeeper.results``.

Keys mirror the supplier SELECT list one for one; ``active`` is the
0/1 column presented as a boolean.
"""

from __future__ import annotations

from pawkeeper.common import row_converter
from pawkeeper.results import ActiveResult, CreatedResult


class Supplier(ActiveResult, CreatedResult):
    id: int
    code: str
    name: str
    email: str | None
    phone: str | None
    lead_time_days: int


supplier_from_row = row_converter(Supplier, "active")
