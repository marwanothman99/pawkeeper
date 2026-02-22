"""Data-quality checks over medicine stock and pharmacy dispensing.

Batch quantities are recomputed from the movement ledger sum, and
the recorded balance chain is re-walked in SQL. The controlled
subset reuses the register balance proof rather than re-deriving
it, and the generic chain check excludes controlled medicines so a
break is reported once, by the stricter proof.
"""

from __future__ import annotations

from datetime import timedelta

from vetora.controlled_audit import balance_findings
from vetora.quality_types import CheckSpec, ProbeFinding, QualityContext
from vetora.store import Store
from vetora.validation import format_instant


def _controlled_balance(store: Store, context: QualityContext) -> list[ProbeFinding]:
    """Surface the controlled register proof as quality findings."""
    end = format_instant(context.as_of + timedelta(seconds=1))
    findings: list[ProbeFinding] = []
    for row in balance_findings(store, end, context.branch_id, None):
        if row["finding"] == "balance_break":
            findings.append(
                (
                    "stock_movement",
                    int(row["movement_id"]),
                    f"controlled {row['sku']} lot {row['lot']} balance_after"
                    f" {row['balance_after']} != expected {row['expected_balance']}",
                    int(row["branch_id"]),
                )
            )
        else:
            findings.append(
                (
                    "medicine_batch",
                    int(row["batch_id"]),
                    f"controlled {row['sku']} lot {row['lot']} on hand"
                    f" {row['quantity_on_hand']} != last recorded balance"
                    f" {row['last_recorded_balance']}",
                    int(row["branch_id"]),
                )
            )
    return findings


# The pharmacy checks share their joins and branch filter; the
# fragments keep a finding's branch attribution identical across them.
_RX_MEDICINE_JOIN = " JOIN medicines m ON m.id = p.medicine_id"
_EVENT_JOINS = " JOIN prescriptions p ON p.id = e.prescription_id" + _RX_MEDICINE_JOIN
_RX_BRANCH_ORDER = " AND (:branch_id IS NULL OR p.branch_id = :branch_id) ORDER BY p.id"
_EVENT_BRANCH_ORDER = " AND (:branch_id IS NULL OR p.branch_id = :branch_id) ORDER BY e.id"


CHECKS: tuple[CheckSpec, ...] = (
    CheckSpec(
        code="stock_batch_ledger_mismatch",
        severity="error",
        entity="medicine_batch",
        description="Batch on-hand quantity disagrees with the movement ledger sum",
        branch_scoped=True,
        sql=(
            "SELECT b.id AS entity_id,"
            " m.sku || ' lot ' || b.lot || ' on hand ' || b.quantity_on_hand"
            " || ' but movements sum to '"
            " || COALESCE(SUM(s.quantity_delta), 0) AS detail,"
            " b.branch_id AS branch_id FROM medicine_batches b"
            " JOIN medicines m ON m.id = b.medicine_id"
            " LEFT JOIN stock_movements s ON s.batch_id = b.id"
            " WHERE (:branch_id IS NULL OR b.branch_id = :branch_id)"
            " GROUP BY b.id, m.sku, b.lot, b.quantity_on_hand, b.branch_id"
            " HAVING b.quantity_on_hand != COALESCE(SUM(s.quantity_delta), 0)"
            " ORDER BY b.id"
        ),
    ),
    CheckSpec(
        code="stock_balance_chain_break",
        severity="error",
        entity="stock_movement",
        description="Non-controlled movement balance chain breaks",
        branch_scoped=True,
        sql=(
            "WITH chained AS ("
            " SELECT s.id AS movement_id, b.branch_id, m.sku, b.lot, s.balance_after,"
            " COALESCE(LAG(s.balance_after) OVER"
            "          (PARTITION BY s.batch_id ORDER BY s.id), 0)"
            "   + s.quantity_delta AS expected_balance"
            " FROM stock_movements s JOIN medicine_batches b ON b.id = s.batch_id"
            " JOIN medicines m ON m.id = b.medicine_id"
            " WHERE m.controlled = 0"
            " AND (:branch_id IS NULL OR b.branch_id = :branch_id))"
            " SELECT movement_id AS entity_id,"
            " sku || ' lot ' || lot || ' balance_after ' || balance_after"
            " || ' != expected ' || expected_balance AS detail,"
            " branch_id FROM chained WHERE balance_after != expected_balance"
            " ORDER BY movement_id"
        ),
    ),
    CheckSpec(
        code="controlled_balance_break",
        severity="error",
        entity="medicine_batch",
        description="Controlled register balance proof breaks (shared proof)",
        branch_scoped=True,
        probe=_controlled_balance,
    ),
    CheckSpec(
        code="stock_batch_expired_on_hand",
        severity="warning",
        entity="medicine_batch",
        description="Expired batches still holding stock",
        branch_scoped=True,
        sql=(
            "SELECT b.id AS entity_id,"
            " m.sku || ' lot ' || b.lot || ' expired ' || b.expires_on"
            " || ' with ' || b.quantity_on_hand || ' on hand' AS detail,"
            " b.branch_id AS branch_id FROM medicine_batches b"
            " JOIN medicines m ON m.id = b.medicine_id"
            " WHERE b.expires_on < :today AND b.quantity_on_hand > 0"
            " AND (:branch_id IS NULL OR b.branch_id = :branch_id) ORDER BY b.id"
        ),
    ),
    CheckSpec(
        code="prescription_expired_active",
        severity="warning",
        entity="prescription",
        description="Active prescriptions past their expiry date",
        branch_scoped=True,
        sql=(
            "SELECT p.id AS entity_id,"  # noqa: S608 - closed fragments
            " m.sku || ' prescription for animal ' || p.animal_id"
            " || ' expired ' || p.expires_on || ' but is still active' AS detail,"
            " p.branch_id AS branch_id FROM prescriptions p"
            + _RX_MEDICINE_JOIN
            + " WHERE p.status = 'active' AND p.expires_on < :today"
            + _RX_BRANCH_ORDER
        ),
    ),
    CheckSpec(
        code="dispensing_without_label",
        severity="warning",
        entity="dispensing_event",
        description="Dispensing events recorded without a printed label",
        branch_scoped=True,
        sql=(
            "SELECT e.id AS entity_id,"  # noqa: S608 - closed fragments
            " m.sku || ' x' || e.quantity || ' dispensed ' || e.dispensed_at"
            " || ' with no label printed' AS detail,"
            " p.branch_id AS branch_id FROM dispensing_events e"
            + _EVENT_JOINS
            + " WHERE e.label_printed = 0"
            + _EVENT_BRANCH_ORDER
        ),
    ),
    CheckSpec(
        code="controlled_dispensing_without_witness",
        severity="error",
        entity="dispensing_event",
        description="Controlled-medicine dispensing with no witness recorded",
        branch_scoped=True,
        sql=(
            "SELECT e.id AS entity_id,"  # noqa: S608 - closed fragments
            " 'controlled ' || m.sku || ' x' || e.quantity || ' dispensed '"
            " || e.dispensed_at || ' with no witness' AS detail,"
            " p.branch_id AS branch_id FROM dispensing_events e"
            + _EVENT_JOINS
            + " WHERE m.controlled = 1 AND e.witness IS NULL"
            + _EVENT_BRANCH_ORDER
        ),
    ),
    CheckSpec(
        code="prescription_over_dispensed",
        severity="error",
        entity="prescription",
        description="Dispensing beyond the authorised prescription total",
        branch_scoped=True,
        sql=(
            "SELECT p.id AS entity_id,"  # noqa: S608 - closed fragments
            " m.sku || ' dispensed ' || COALESCE(SUM(e.quantity), 0)"
            " || ' of ' || p.quantity_prescribed * (p.repeats_authorised + 1)"
            " || ' authorised' AS detail,"
            " p.branch_id AS branch_id FROM prescriptions p"
            + _RX_MEDICINE_JOIN
            + " LEFT JOIN dispensing_events e ON e.prescription_id = p.id"
            " WHERE (:branch_id IS NULL OR p.branch_id = :branch_id)"
            " GROUP BY p.id, m.sku, p.quantity_prescribed,"
            " p.repeats_authorised, p.branch_id"
            " HAVING COALESCE(SUM(e.quantity), 0)"
            "   > p.quantity_prescribed * (p.repeats_authorised + 1)"
            " ORDER BY p.id"
        ),
    ),
)
