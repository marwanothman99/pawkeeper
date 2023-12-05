"""Claim lifecycle: document checklist, submission, decision, closure.

The state machine is draft -> submitted -> under_review -> approved /
partially_approved / denied -> paid -> closed (denied -> closed
directly; paid is reached from ``vetora.claim_payouts`` when payouts
cover the approved amount). Every transition refuses from the wrong
state with a typed error, submission re-runs the eligibility
arithmetic in ``vetora.claims`` and freezes it, and the claim creator
cannot record the insurer's decision.
"""

from __future__ import annotations

from typing import Any

from vetora.claim_eligibility import recompute_eligibility
from vetora.claims import DOCUMENT_KINDS, claim_detail, get_claim
from vetora.common import insert_or_conflict, now_iso
from vetora.errors import InvalidStateError, ValidationError
from vetora.insurance import get_policy
from vetora.money import format_cents, parse_cents, split_cents
from vetora.store import Store
from vetora.validation import (
    format_instant,
    optional_text,
    parse_date,
    parse_instant,
    require_actor,
    require_choice,
    require_text,
)


def add_document(
    store: Store,
    *,
    actor: str,
    claim_id: int,
    kind: str,
    reference: str,
    received_on: str,
) -> dict[str, Any]:
    actor = require_actor(actor)
    require_choice(kind, DOCUMENT_KINDS, field="document kind")
    clean_reference = require_text(reference, field="document reference", max_length=200)
    received = parse_date(received_on, field="received on")
    with store.transaction():
        claim = get_claim(store, claim_id)
        if claim["status"] not in ("draft", "submitted", "under_review"):
            raise InvalidStateError(f"claim {claim_id} is {claim['status']}; documents are closed")
        document_id = insert_or_conflict(
            store,
            "INSERT INTO claim_documents (claim_id, kind, reference, received_on,"
            " recorded_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (claim_id, kind, clean_reference, received.isoformat(), actor, now_iso()),
            conflict=f"claim {claim_id} already has {kind} document {clean_reference}",
        )
        store.audit(
            actor, "add_document", "claim", claim_id, f"{kind}: {clean_reference}", now_iso()
        )
    return {
        "id": document_id,
        "claim_id": claim_id,
        "kind": kind,
        "reference": clean_reference,
        "received_on": received.isoformat(),
        "recorded_by": actor,
    }


def submit_claim(
    store: Store, *, actor: str, claim_id: int, submitted_at: str | None = None
) -> dict[str, Any]:
    actor = require_actor(actor)
    stamp = (
        format_instant(parse_instant(submitted_at, field="submitted at"))
        if submitted_at
        else now_iso()
    )
    with store.transaction():
        detail = claim_detail(store, claim_id)
        claim = detail["claim"]
        if claim["status"] != "draft":
            raise InvalidStateError(f"claim {claim_id} is {claim['status']}; only drafts submit")
        if stamp[:10] < str(claim["incident_on"]):
            raise ValidationError("submitted at must not be before the incident")
        missing = detail["checklist"]["missing"]
        if missing:
            raise InvalidStateError(
                f"claim {claim_id} cannot submit; missing document(s): {', '.join(missing)}"
            )
        policy = get_policy(store, int(claim["policy_id"]))
        if policy["status"] == "cancelled":
            raise InvalidStateError(f"policy {policy['id']} is cancelled; claim cannot submit")
        claimable = int(claim["claimed_cents"]) - int(claim["excluded_cents"])
        figures = recompute_eligibility(
            store,
            policy,
            claim_id=claim_id,
            incident_on=str(claim["incident_on"]),
            claimable_cents=claimable,
        )
        store.connection.execute(
            "UPDATE claims SET status = 'submitted', submitted_by = ?, submitted_at = ?,"
            " deductible_applied_cents = ?, excess_applied_cents = ?, eligible_cents = ?"
            " WHERE id = ?",
            (
                actor,
                stamp,
                figures["deductible_applied_cents"],
                figures["excess_applied_cents"],
                figures["eligible_cents"],
                claim_id,
            ),
        )
        shares = split_cents(
            figures["eligible_cents"],
            [0 if line["excluded"] else int(line["amount_cents"]) for line in detail["lines"]],
        )
        store.connection.executemany(
            "UPDATE claim_lines SET eligible_cents = ? WHERE id = ?",
            [(share, line["id"]) for share, line in zip(shares, detail["lines"], strict=True)],
        )
        store.audit(
            actor, "submit", "claim", claim_id, format_cents(figures["eligible_cents"]), now_iso()
        )
    return get_claim(store, claim_id)


def review_claim(store: Store, *, actor: str, claim_id: int) -> dict[str, Any]:
    actor = require_actor(actor)
    with store.transaction():
        claim = get_claim(store, claim_id)
        if claim["status"] != "submitted":
            raise InvalidStateError(
                f"claim {claim_id} is {claim['status']}; only submitted claims enter review"
            )
        store.connection.execute(
            "UPDATE claims SET status = 'under_review', reviewed_by = ? WHERE id = ?",
            (actor, claim_id),
        )
        store.audit(actor, "review", "claim", claim_id, "", now_iso())
    return get_claim(store, claim_id)


def decide_claim(
    store: Store,
    *,
    actor: str,
    claim_id: int,
    approved: str,
    denial_reason: str | None = None,
    decided_at: str | None = None,
) -> dict[str, Any]:
    """Record the insurer's decision; approved never exceeds eligible."""
    actor = require_actor(actor)
    approved_cents = parse_cents(approved, field="approved amount")
    if approved_cents < 0:
        raise ValidationError("approved amount must not be negative")
    clean_reason = optional_text(denial_reason, field="denial reason", max_length=500)
    stamp = (
        format_instant(parse_instant(decided_at, field="decided at")) if decided_at else now_iso()
    )
    with store.transaction():
        claim = get_claim(store, claim_id)
        if claim["status"] != "under_review":
            raise InvalidStateError(
                f"claim {claim_id} is {claim['status']}; decisions need an under-review claim"
            )
        if claim["created_by"] == actor:
            raise InvalidStateError(
                "segregation of duties: the claim creator cannot record its decision"
            )
        if stamp < str(claim["submitted_at"]):
            raise ValidationError("decided at must not be before submission")
        if approved_cents > int(claim["eligible_cents"]):
            raise ValidationError(
                f"approved {format_cents(approved_cents)} exceeds the eligible"
                f" {claim['eligible']}"
            )
        if approved_cents == 0 and clean_reason is None:
            raise ValidationError("a denied claim needs a denial reason")
        status = (
            "denied"
            if approved_cents == 0
            else "approved"
            if approved_cents == int(claim["eligible_cents"])
            else "partially_approved"
        )
        store.connection.execute(
            "UPDATE claims SET status = ?, approved_cents = ?, denial_reason = ?,"
            " decided_by = ?, decided_at = ? WHERE id = ?",
            (status, approved_cents, clean_reason, actor, stamp, claim_id),
        )
        store.audit(
            actor,
            "decide",
            "claim",
            claim_id,
            f"{status}: {format_cents(approved_cents)}",
            now_iso(),
        )
    return get_claim(store, claim_id)


def close_claim(store: Store, *, actor: str, claim_id: int) -> dict[str, Any]:
    actor = require_actor(actor)
    with store.transaction():
        claim = get_claim(store, claim_id)
        if claim["status"] not in ("denied", "paid"):
            raise InvalidStateError(
                f"claim {claim_id} is {claim['status']}; only denied or paid claims close"
            )
        store.connection.execute(
            "UPDATE claims SET status = 'closed', closed_by = ?, closed_at = ? WHERE id = ?",
            (actor, now_iso(), claim_id),
        )
        store.audit(actor, "close", "claim", claim_id, "", now_iso())
    return get_claim(store, claim_id)
