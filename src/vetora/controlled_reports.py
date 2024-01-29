"""Controlled-drug waste/expiry and actor/witness activity reports.

Read-only companions to ``vetora.controlled_audit``: what was wasted
and why, what expired stock is still on hand, and which actor/witness
patterns cross the documented review thresholds. A pattern finding
means "a human should look", never that anything is wrong.
"""

from __future__ import annotations

from typing import Any

from vetora.common import row_dict
from vetora.controlled_audit import REGISTER_JOIN, SCOPE_FILTER, audit_scope
from vetora.store import Store

# Deterministic review thresholds, documented in docs/command-reference.md.
PAIR_FREQUENCY_THRESHOLD = 5
AFTER_HOURS_THRESHOLD = 3
AFTER_HOURS_START = 22
AFTER_HOURS_END = 6
WITNESS_CONCENTRATION_PERCENT = 80


def waste_audit(
    store: Store,
    *,
    from_date: str,
    to_date: str,
    branch: str | int | None = None,
    sku: str | None = None,
) -> dict[str, Any]:
    """Wasted controlled units by reason and witness, plus expired stock
    still on hand at the period end."""
    start, end, branch_id, clean_sku = audit_scope(store, from_date, to_date, branch, sku)
    wasted = store.connection.execute(
        "SELECT br.code AS branch_code, m.sku, m.unit, s.reason, s.witness,"
        " COUNT(*) AS movements, COALESCE(SUM(-s.quantity_delta), 0) AS units_wasted"
        + REGISTER_JOIN
        + " AND s.kind = 'waste' AND s.created_at >= ? AND s.created_at < ?"
        + SCOPE_FILTER
        + " GROUP BY br.code, m.sku, m.unit, s.reason, s.witness"
        " ORDER BY br.code, m.sku, s.reason, s.witness",
        (start, end, branch_id, branch_id, clean_sku, clean_sku),
    ).fetchall()
    expired = store.connection.execute(
        "SELECT br.code AS branch_code, m.sku, m.unit, b.lot, b.expires_on,"
        " b.quantity_on_hand FROM medicine_batches b"
        " JOIN medicines m ON m.id = b.medicine_id"
        " JOIN branches br ON br.id = b.branch_id"
        " WHERE m.controlled = 1 AND b.quantity_on_hand > 0 AND b.expires_on <= ?"
        " AND (? IS NULL OR b.branch_id = ?) AND (? IS NULL OR m.sku = ?)"
        " ORDER BY b.expires_on, br.code, m.sku, b.id",
        (to_date, branch_id, branch_id, clean_sku, clean_sku),
    ).fetchall()
    wasted_rows = [row_dict(row) for row in wasted]
    return {
        "from_date": from_date,
        "to_date": to_date,
        "wasted": wasted_rows,
        "total_units_wasted": sum(int(row["units_wasted"]) for row in wasted_rows),
        "expired_on_hand": [row_dict(row) for row in expired],
    }


def activity_report(
    store: Store,
    *,
    from_date: str,
    to_date: str,
    branch: str | int | None = None,
    sku: str | None = None,
) -> dict[str, Any]:
    """Actor/witness patterns for review at documented thresholds.

    A finding means "a human should look", never that anything is
    wrong: the same pair working together, movements outside
    06:00-22:00 UTC, or one witness covering almost all of an
    actor's controlled movements are each ordinary in a small clinic
    and exactly what an auditor samples first.
    """
    start, end, branch_id, clean_sku = audit_scope(store, from_date, to_date, branch, sku)
    scoped = REGISTER_JOIN + " AND s.created_at >= ? AND s.created_at < ?" + SCOPE_FILTER
    params = (start, end, branch_id, branch_id, clean_sku, clean_sku)
    pairs = store.connection.execute(
        "SELECT s.actor, s.witness, COUNT(*) AS movements"
        + scoped
        + " AND s.witness IS NOT NULL GROUP BY s.actor, s.witness"
        " HAVING COUNT(*) >= ? ORDER BY movements DESC, s.actor, s.witness",
        (*params, PAIR_FREQUENCY_THRESHOLD),
    ).fetchall()
    after_hours = store.connection.execute(
        "SELECT s.actor, COUNT(*) AS movements"
        + scoped
        + " AND (CAST(strftime('%H', s.created_at) AS INTEGER) >= ?"
        "      OR CAST(strftime('%H', s.created_at) AS INTEGER) < ?)"
        " GROUP BY s.actor HAVING COUNT(*) >= ? ORDER BY movements DESC, s.actor",
        (*params, AFTER_HOURS_START, AFTER_HOURS_END, AFTER_HOURS_THRESHOLD),
    ).fetchall()
    concentration = store.connection.execute(
        "WITH totals AS ("
        " SELECT s2.actor AS actor, COUNT(*) AS actor_movements"
        " FROM stock_movements s2 JOIN medicine_batches b2 ON b2.id = s2.batch_id"
        " JOIN medicines m2 ON m2.id = b2.medicine_id"
        " WHERE m2.controlled = 1 AND s2.created_at >= ? AND s2.created_at < ?"
        " AND (? IS NULL OR b2.branch_id = ?) AND (? IS NULL OR m2.sku = ?)"
        " GROUP BY s2.actor)"
        " SELECT s.actor, s.witness, COUNT(*) AS movements, t.actor_movements"
        " FROM stock_movements s JOIN medicine_batches b ON b.id = s.batch_id"
        " JOIN medicines m ON m.id = b.medicine_id"
        " JOIN totals t ON t.actor = s.actor"
        " WHERE m.controlled = 1 AND s.created_at >= ? AND s.created_at < ?"
        " AND (? IS NULL OR b.branch_id = ?) AND (? IS NULL OR m.sku = ?)"
        " AND s.witness IS NOT NULL GROUP BY s.actor, s.witness, t.actor_movements"
        " HAVING COUNT(*) >= ? AND COUNT(*) * 100 >= t.actor_movements * ?"
        " ORDER BY s.actor, s.witness",
        (*params, *params, PAIR_FREQUENCY_THRESHOLD, WITNESS_CONCENTRATION_PERCENT),
    ).fetchall()
    findings: list[dict[str, Any]] = [
        {
            "pattern": "same_actor_witness_pair",
            "threshold": PAIR_FREQUENCY_THRESHOLD,
            **row_dict(row),
        }
        for row in pairs
    ]
    findings.extend(
        {
            "pattern": "after_hours_movements",
            "threshold": AFTER_HOURS_THRESHOLD,
            "window_utc": f"{AFTER_HOURS_START:02d}:00-{AFTER_HOURS_END:02d}:00",
            **row_dict(row),
        }
        for row in after_hours
    )
    findings.extend(
        {
            "pattern": "witness_concentration",
            "threshold_percent": WITNESS_CONCENTRATION_PERCENT,
            **row_dict(row),
        }
        for row in concentration
    )
    return {
        "from_date": from_date,
        "to_date": to_date,
        "findings": findings,
        "failed": len(findings),
    }
