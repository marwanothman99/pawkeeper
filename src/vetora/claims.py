"""Insurance claims: eligibility arithmetic and the claim lifecycle.

Eligible amount, in order, all integer cents with floor rounding at
each percentage step (the remainder is the owner's, never invented):
excluded lines come off first; then the policy-year deductible still
remaining; then the fixed per-claim excess; then coverage percent;
then the owner's co-pay percent; finally the annual limit still
remaining in the policy year containing the incident. In-flight
(submitted/under-review) claims reserve their eligible amount and
deductible; decided claims commit their approved amount; denied and
draft claims commit nothing. A draft's figures are an estimate -
submission recomputes and freezes them. The claim-level eligible
amount is allocated back to non-excluded lines by largest remainder
(``money.split_cents``) so line shares sum exactly.

The lifecycle itself lives in ``vetora.claim_lifecycle``.
"""

from __future__ import annotations

import json
from typing import Any

from vetora.billing import get_invoice
from vetora.claim_eligibility import recompute_eligibility
from vetora.clinical import get_visit
from vetora.common import insert_or_conflict, now_iso, row_dict
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.insurance import get_policy
from vetora.money import format_cents, split_cents
from vetora.store import Store
from vetora.validation import (
    parse_date,
    require_actor,
    require_choice,
    require_positive_id,
    require_text,
)

CLAIM_STATUSES = (
    "draft",
    "submitted",
    "under_review",
    "approved",
    "partially_approved",
    "denied",
    "paid",
    "closed",
)
DOCUMENT_KINDS = ("invoice", "clinical_notes", "lab_results", "other")

_CLAIM_SELECT = (
    "SELECT c.*, p.policy_number, p.insurer_id, i.name AS insurer_name,"
    " p.animal_id, a.name AS animal_name, a.owner_id,"
    " COALESCE((SELECT SUM(amount_cents) FROM claim_payouts WHERE claim_id = c.id), 0)"
    " AS paid_cents"
    " FROM claims c JOIN policies p ON p.id = c.policy_id"
    " JOIN insurers i ON i.id = p.insurer_id JOIN animals a ON a.id = p.animal_id"
)


def _claim_money(row: dict[str, Any]) -> dict[str, Any]:
    for key in ("claimed_cents", "excluded_cents", "eligible_cents", "paid_cents"):
        row[key.removesuffix("_cents")] = format_cents(int(row[key]))
    approved = row["approved_cents"]
    row["approved"] = format_cents(int(approved)) if approved is not None else None
    row["outstanding_approved_cents"] = (
        int(approved) - int(row["paid_cents"]) if approved is not None else 0
    )
    row["requires_lab"] = bool(row["requires_lab"])
    return row


def create_claim(
    store: Store,
    *,
    actor: str,
    policy_id: int,
    invoice_ids: tuple[int, ...],
    incident_on: str,
    description: str,
    visit_id: int | None = None,
    diagnosis_code: str | None = None,
    requires_lab: bool = False,
) -> dict[str, Any]:
    actor = require_actor(actor)
    clean_description = require_text(description, field="description", max_length=500)
    incident = parse_date(incident_on, field="incident on")
    clean_code = (
        require_text(diagnosis_code, field="diagnosis code", max_length=32).upper()
        if diagnosis_code
        else None
    )
    if not invoice_ids or len(set(invoice_ids)) != len(invoice_ids):
        raise ValidationError("give each invoice id once, at least one")
    for invoice_id in invoice_ids:
        require_positive_id(invoice_id, field="invoice id")
    with store.transaction():
        policy = get_policy(store, policy_id)
        if policy["status"] == "cancelled":
            raise InvalidStateError(f"policy {policy_id} is cancelled; no new claims")
        if not str(policy["starts_on"]) <= incident.isoformat() <= str(policy["ends_on"]):
            raise ValidationError(
                f"incident {incident} is outside the policy period"
                f" {policy['starts_on']} to {policy['ends_on']}"
            )
        if visit_id is not None and get_visit(store, visit_id)["animal_id"] != policy["animal_id"]:
            raise ValidationError("visit is for a different animal than the policy")
        invoices = [get_invoice(store, invoice_id) for invoice_id in invoice_ids]
        for invoice in invoices:
            if invoice["owner_id"] != policy["owner_id"]:
                raise ValidationError(
                    f"invoice {invoice['id']} belongs to a different owner than the policy"
                )
            if invoice["status"] not in ("issued", "partially_paid", "paid"):
                raise InvalidStateError(
                    f"invoice {invoice['id']} is {invoice['status']};"
                    " claims need an issued invoice"
                )
        lines = store.connection.execute(
            "SELECT id, invoice_id, description, quantity * unit_cents AS amount_cents"
            " FROM invoice_lines"
            " WHERE invoice_id IN (SELECT value FROM json_each(?)) ORDER BY invoice_id, id",
            (json.dumps(list(invoice_ids)),),
        ).fetchall()
        if not lines:
            raise ValidationError("the given invoices have no lines to claim")
        exclusions = store.connection.execute(
            "SELECT kind, pattern FROM policy_exclusions WHERE policy_id = ?", (policy_id,)
        ).fetchall()
        codes = {str(row["pattern"]) for row in exclusions if row["kind"] == "diagnosis_code"}
        texts = [str(row["pattern"]).lower() for row in exclusions if row["kind"] == "text"]
        diagnosis_excluded = clean_code is not None and clean_code in codes
        assessed: list[tuple[Any, str | None]] = []
        for line in lines:
            reason = None
            if diagnosis_excluded:
                reason = f"diagnosis {clean_code} is excluded"
            else:
                matched = next(
                    (text for text in texts if text in str(line["description"]).lower()), None
                )
                if matched is not None:
                    reason = f"matches excluded text {matched!r}"
            assessed.append((line, reason))
        claimed = sum(int(line["amount_cents"]) for line, _ in assessed)
        excluded = sum(int(line["amount_cents"]) for line, reason in assessed if reason)
        figures = recompute_eligibility(
            store,
            policy,
            claim_id=0,
            incident_on=incident.isoformat(),
            claimable_cents=claimed - excluded,
        )
        claim_id = insert_or_conflict(
            store,
            "INSERT INTO claims (policy_id, visit_id, incident_on, diagnosis_code,"
            " description, requires_lab, claimed_cents, excluded_cents,"
            " deductible_applied_cents, excess_applied_cents, eligible_cents,"
            " created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                policy_id,
                visit_id,
                incident.isoformat(),
                clean_code,
                clean_description,
                1 if requires_lab else 0,
                claimed,
                excluded,
                figures["deductible_applied_cents"],
                figures["excess_applied_cents"],
                figures["eligible_cents"],
                actor,
                now_iso(),
            ),
            conflict="claim conflicts with an existing record",
        )
        shares = split_cents(
            figures["eligible_cents"],
            [0 if reason else int(line["amount_cents"]) for line, reason in assessed],
        )
        for (line, reason), share in zip(assessed, shares, strict=True):
            insert_or_conflict(
                store,
                "INSERT INTO claim_lines (claim_id, invoice_id, invoice_line_id,"
                " description, amount_cents, excluded, exclusion_reason,"
                " eligible_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    claim_id,
                    line["invoice_id"],
                    line["id"],
                    line["description"],
                    line["amount_cents"],
                    1 if reason else 0,
                    reason,
                    share,
                    now_iso(),
                ),
                conflict=f"invoice line {line['id']} is already on a claim",
            )
        store.audit(actor, "create", "claim", claim_id, clean_description, now_iso())
    return claim_detail(store, claim_id)


def get_claim(store: Store, claim_id: int) -> dict[str, Any]:
    require_positive_id(claim_id, field="claim id")
    row = store.connection.execute(_CLAIM_SELECT + " WHERE c.id = ?", (claim_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"claim {claim_id} does not exist")
    return _claim_money(row_dict(row))


def list_claims(
    store: Store,
    *,
    policy_id: int | None = None,
    insurer_id: int | None = None,
    status: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    require_choice(status, CLAIM_STATUSES, field="status")
    if limit <= 0:
        raise ValidationError("limit must be positive")
    rows = store.connection.execute(
        _CLAIM_SELECT + " WHERE (? IS NULL OR c.policy_id = ?) AND (? IS NULL OR p.insurer_id = ?)"
        " AND (? IS NULL OR c.status = ?) ORDER BY c.id DESC LIMIT ?",
        (policy_id, policy_id, insurer_id, insurer_id, status, status, limit),
    ).fetchall()
    return [_claim_money(row_dict(row)) for row in rows]


def required_documents(claim: dict[str, Any]) -> list[str]:
    required = ["invoice", "clinical_notes"]
    if claim["requires_lab"]:
        required.append("lab_results")
    return required


def claim_detail(store: Store, claim_id: int) -> dict[str, Any]:
    claim = get_claim(store, claim_id)
    lines = store.connection.execute(
        "SELECT id, claim_id, invoice_id, invoice_line_id, description, amount_cents,"
        " excluded, exclusion_reason, eligible_cents FROM claim_lines"
        " WHERE claim_id = ? ORDER BY id",
        (claim_id,),
    ).fetchall()
    documents = store.connection.execute(
        "SELECT id, claim_id, kind, reference, received_on, recorded_by, created_at"
        " FROM claim_documents WHERE claim_id = ? ORDER BY kind, id",
        (claim_id,),
    ).fetchall()
    payouts = store.connection.execute(
        "SELECT id, claim_id, invoice_id, payment_id, amount_cents, recorded_by,"
        " paid_at, created_at FROM claim_payouts WHERE claim_id = ? ORDER BY paid_at, id",
        (claim_id,),
    ).fetchall()
    present = sorted({str(row["kind"]) for row in documents})
    required = required_documents(claim)
    return {
        "claim": claim,
        "lines": [{**row_dict(row), "excluded": bool(row["excluded"])} for row in lines],
        "documents": [row_dict(row) for row in documents],
        "checklist": {
            "required": required,
            "present": present,
            "missing": [kind for kind in required if kind not in present],
        },
        "payouts": [row_dict(row) for row in payouts],
    }
