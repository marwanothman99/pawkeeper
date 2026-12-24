"""Controlled-drug register audit: proof, witness, waste, activity.

The register is the stock movement ledger for controlled medicines.
This module reads it the way an external auditor would: recompute the
running balance in SQL and flag every break as a typed finding, check
that every movement (surgery administrations included) had a witness
distinct from the actor, summarise waste and expired stock, and
surface actor/witness patterns worth a human look. Findings are
patterns for review, never accusations. Exports carry a SHA-256 hash
chain over the entries so tampering with an exported register is
detectable offline by recomputing the chain.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pawkeeper.branches import branch_filter_id
from pawkeeper.common import row_dict
from pawkeeper.errors import ValidationError
from pawkeeper.inventory import get_medicine
from pawkeeper.results_inventory import Medicine
from pawkeeper.store import Store
from pawkeeper.validation import period_bounds

REGISTER_JOIN = (
    " FROM stock_movements s JOIN medicine_batches b ON b.id = s.batch_id"
    " JOIN medicines m ON m.id = b.medicine_id"
    " JOIN branches br ON br.id = b.branch_id WHERE m.controlled = 1"
)
SCOPE_FILTER = " AND (? IS NULL OR b.branch_id = ?) AND (? IS NULL OR m.sku = ?)"
_ENTRY_SELECT = (
    "SELECT s.id AS movement_id, br.code AS branch_code, m.sku, m.name, m.unit,"
    " b.lot, s.kind, s.quantity_delta, s.balance_after, s.reason, s.actor,"
    " s.witness, s.animal_id, s.visit_id, s.surgery_case_id, s.created_at"
)


def require_controlled_medicine(store: Store, sku: str) -> Medicine:
    """The named medicine, refusing a non-controlled one for audit work."""
    medicine = get_medicine(store, sku)
    if not medicine["controlled"]:
        raise ValidationError(f"{medicine['sku']} is not a controlled medicine")
    return medicine


@dataclass(frozen=True)
class AuditPeriod:
    """One audit scope: a date period, optionally one branch/medicine."""

    from_date: str
    to_date: str
    branch: str | int | None = None
    sku: str | None = None


def audit_scope(store: Store, period: AuditPeriod) -> tuple[str, str, int | None, str | None]:
    start, end, _days = period_bounds(period.from_date, period.to_date)
    clean_sku = require_controlled_medicine(store, period.sku)["sku"] if period.sku else None
    return start, end, branch_filter_id(store, period.branch), clean_sku


def findings_result(period: AuditPeriod, findings: list[dict[str, Any]]) -> dict[str, Any]:
    """The shared audit answer: period, typed findings, failed count."""
    return {
        "from_date": period.from_date,
        "to_date": period.to_date,
        "findings": findings,
        "failed": len(findings),
    }


def register_extract(store: Store, period: AuditPeriod) -> dict[str, Any]:
    """Register entries for a period with a recomputed balance proof.

    Per branch and medicine, opening (movements before the period)
    plus period movements must equal closing (movements before the
    period ends), all aggregated in SQL. Breaks in the recorded
    per-batch ``balance_after`` chain, and batches whose quantity on
    hand disagrees with their last recorded balance, are typed
    findings; ``failed`` counts them so the CLI exits 1.
    """
    start, end, branch_id, clean_sku = audit_scope(store, period)
    params = (start, end, branch_id, branch_id, clean_sku, clean_sku)
    entries = [
        row_dict(row)
        for row in store.connection.execute(
            _ENTRY_SELECT
            + REGISTER_JOIN
            + " AND s.created_at >= ? AND s.created_at < ?"
            + SCOPE_FILTER
            + " ORDER BY s.id",
            params,
        ).fetchall()
    ]
    proofs = [
        row_dict(row)
        for row in store.connection.execute(
            "SELECT br.code AS branch_code, m.sku, m.unit,"
            " COALESCE(SUM(CASE WHEN s.created_at < ? THEN s.quantity_delta END), 0)"
            "   AS opening_units,"
            " COALESCE(SUM(CASE WHEN s.created_at >= ? THEN s.quantity_delta END), 0)"
            "   AS movement_units,"
            " COALESCE(SUM(s.quantity_delta), 0) AS closing_units"
            + REGISTER_JOIN
            + " AND s.created_at < ?"
            + SCOPE_FILTER
            + " GROUP BY br.code, m.sku, m.unit ORDER BY br.code, m.sku",
            (start, start, end, branch_id, branch_id, clean_sku, clean_sku),
        ).fetchall()
    ]
    findings = balance_findings(store, end, branch_id, clean_sku)
    broken = {(f["branch_code"], f["sku"]) for f in findings}
    for proof in proofs:
        proof["balanced"] = (
            proof["opening_units"] + proof["movement_units"] == proof["closing_units"]
            and (proof["branch_code"], proof["sku"]) not in broken
        )
    return {
        "from_date": period.from_date,
        "to_date": period.to_date,
        "entries": entries,
        "proofs": proofs,
        "findings": findings,
        "failed": len(findings),
    }


def balance_findings(
    store: Store, end: str, branch_id: int | None, sku: str | None
) -> list[dict[str, Any]]:
    """The controlled balance proof, shared with data-quality checks.

    Chain breaks (a movement whose recorded balance is not its
    predecessor plus its delta) and batches whose on-hand quantity
    disagrees with the last recorded balance, for movements before
    ``end``. One home for the proof: the register extract and the
    quality registry both read it from here.
    """
    breaks = store.connection.execute(
        "WITH chained AS ("
        " SELECT s.id AS movement_id, b.branch_id, br.code AS branch_code, m.sku, b.lot,"
        " s.balance_after,"
        " COALESCE(LAG(s.balance_after) OVER (PARTITION BY s.batch_id ORDER BY s.id), 0)"
        "   + s.quantity_delta AS expected_balance"
        " FROM stock_movements s JOIN medicine_batches b ON b.id = s.batch_id"
        " JOIN medicines m ON m.id = b.medicine_id"
        " JOIN branches br ON br.id = b.branch_id"
        " WHERE m.controlled = 1 AND s.created_at < ?"
        " AND (? IS NULL OR b.branch_id = ?) AND (? IS NULL OR m.sku = ?))"
        " SELECT movement_id, branch_id, branch_code, sku, lot, expected_balance, balance_after"
        " FROM chained WHERE balance_after != expected_balance ORDER BY movement_id",
        (end, branch_id, branch_id, sku, sku),
    ).fetchall()
    findings: list[dict[str, Any]] = [
        {"finding": "balance_break", **row_dict(row)} for row in breaks
    ]
    mismatches = store.connection.execute(
        "SELECT b.id AS batch_id, b.branch_id, br.code AS branch_code, m.sku, b.lot,"
        " b.quantity_on_hand,"
        " COALESCE((SELECT s.balance_after FROM stock_movements s"
        "           WHERE s.batch_id = b.id ORDER BY s.id DESC LIMIT 1), 0)"
        "   AS last_recorded_balance"
        " FROM medicine_batches b JOIN medicines m ON m.id = b.medicine_id"
        " JOIN branches br ON br.id = b.branch_id"
        " WHERE m.controlled = 1 AND (? IS NULL OR b.branch_id = ?)"
        " AND (? IS NULL OR m.sku = ?)"
        " AND b.quantity_on_hand != COALESCE((SELECT s.balance_after"
        "     FROM stock_movements s WHERE s.batch_id = b.id"
        "     ORDER BY s.id DESC LIMIT 1), 0) ORDER BY b.id",
        (branch_id, branch_id, sku, sku),
    ).fetchall()
    findings.extend({"finding": "batch_balance_mismatch", **row_dict(row)} for row in mismatches)
    return findings


def witness_audit(store: Store, period: AuditPeriod) -> dict[str, Any]:
    """Every controlled movement must name a witness other than the actor.

    Surgery administrations are checked on their anaesthesia record
    too, and an administered controlled drug with no matching stock
    movement for its case is a finding in its own right.
    """
    start, end, branch_id, clean_sku = audit_scope(store, period)
    rows = store.connection.execute(
        "SELECT s.id AS movement_id, br.code AS branch_code, m.sku, s.kind,"
        " s.actor, s.witness, s.surgery_case_id, s.created_at,"
        " CASE WHEN s.witness IS NULL OR TRIM(s.witness) = ''"
        "      THEN 'missing_witness' ELSE 'witness_is_actor' END AS finding"
        + REGISTER_JOIN
        + " AND s.created_at >= ? AND s.created_at < ?"
        + SCOPE_FILTER
        + " AND (s.witness IS NULL OR TRIM(s.witness) = '' OR TRIM(s.witness) = s.actor)"
        " ORDER BY s.id",
        (start, end, branch_id, branch_id, clean_sku, clean_sku),
    ).fetchall()
    findings: list[dict[str, Any]] = [row_dict(row) for row in rows]
    administrations = store.connection.execute(
        "SELECT d.id AS anaesthesia_drug_id, d.case_id AS surgery_case_id, m.sku,"
        " d.administered_by AS actor, d.witness, d.administered_at AS created_at,"
        " CASE WHEN d.witness IS NULL OR TRIM(d.witness) = ''"
        "      THEN 'missing_witness'"
        "      WHEN TRIM(d.witness) = d.administered_by THEN 'witness_is_actor'"
        "      ELSE 'administration_without_movement' END AS finding"
        " FROM anaesthesia_drugs d JOIN medicines m ON m.id = d.medicine_id"
        " JOIN surgery_cases c ON c.id = d.case_id"
        " JOIN rooms r ON r.id = c.theatre_room_id"
        " WHERE m.controlled = 1 AND d.status = 'administered'"
        " AND d.administered_at >= ? AND d.administered_at < ?"
        " AND (? IS NULL OR r.branch_id = ?) AND (? IS NULL OR m.sku = ?)"
        " AND (d.witness IS NULL OR TRIM(d.witness) = ''"
        "      OR TRIM(d.witness) = d.administered_by"
        "      OR NOT EXISTS (SELECT 1 FROM stock_movements s"
        "                     JOIN medicine_batches b ON b.id = s.batch_id"
        "                     WHERE s.surgery_case_id = d.case_id"
        "                     AND b.medicine_id = d.medicine_id))"
        " ORDER BY d.id",
        (start, end, branch_id, branch_id, clean_sku, clean_sku),
    ).fetchall()
    findings.extend(row_dict(row) for row in administrations)
    return findings_result(period, findings)
