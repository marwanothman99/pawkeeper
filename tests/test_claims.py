"""Claims: eligibility arithmetic, exclusions, checklist and lifecycle."""

from __future__ import annotations

import pytest
from tests.conftest import ACTOR
from tests.test_insurance import make_policy

from vetora.billing import add_invoice_line, create_invoice, issue_invoice
from vetora.claim_lifecycle import (
    add_document,
    close_claim,
    decide_claim,
    review_claim,
    submit_claim,
)
from vetora.claims import claim_detail, create_claim, list_claims
from vetora.errors import ConflictError, InvalidStateError, ValidationError
from vetora.registry import create_owner
from vetora.store import Store

MANAGER = "manager"


def issued_invoice(
    store: Store, owner_id: int, lines: list[tuple[str, str]], *, creator: str = ACTOR
) -> int:
    invoice = create_invoice(store, actor=creator, owner_id=owner_id)
    for description, price in lines:
        add_invoice_line(
            store,
            actor=creator,
            invoice_id=int(invoice["id"]),
            description=description,
            unit_price=price,
        )
    issue_invoice(store, actor=MANAGER, invoice_id=int(invoice["id"]))
    return int(invoice["id"])


def draft_claim(
    store: Store, clinic: dict[str, int], lines: list[tuple[str, str]], **policy: object
) -> dict[str, object]:
    detail = make_policy(store, clinic, **policy)
    invoice_id = issued_invoice(store, clinic["owner_id"], lines)
    return create_claim(
        store,
        actor=ACTOR,
        policy_id=int(detail["policy"]["id"]),  # type: ignore[index]
        invoice_ids=(invoice_id,),
        incident_on="2026-03-01",
        description="limp investigation",
    )


def attach_required(store: Store, claim_id: int, *, lab: bool = False) -> None:
    kinds = ["invoice", "clinical_notes"] + (["lab_results"] if lab else [])
    for kind in kinds:
        add_document(
            store,
            actor=ACTOR,
            claim_id=claim_id,
            kind=kind,
            reference=f"{kind}-1",
            received_on="2026-03-02",
        )


def test_eligibility_exact_arithmetic_and_exclusions(store: Store, clinic: dict[str, int]) -> None:
    detail = draft_claim(store, clinic, [("Surgery", "1000.00"), ("Dental cleaning", "100.00")])
    claim = detail["claim"]  # type: ignore[assignment]
    # Claimable 1000.00; deductible 100, excess 25, coverage 80%, co-pay 10%.
    assert claim["claimed"] == "1100.00"  # type: ignore[index]
    assert claim["excluded"] == "100.00"  # type: ignore[index]
    assert claim["deductible_applied_cents"] == 10000  # type: ignore[index]
    assert claim["excess_applied_cents"] == 2500  # type: ignore[index]
    assert claim["eligible"] == "630.00"  # type: ignore[index]
    lines = {line["description"]: line for line in detail["lines"]}  # type: ignore[union-attr]
    assert lines["Surgery"]["eligible_cents"] == 63000
    assert lines["Dental cleaning"]["excluded"] is True
    assert "dental" in lines["Dental cleaning"]["exclusion_reason"]


def test_deductible_and_limit_exhaustion_across_claims(
    store: Store, clinic: dict[str, int]
) -> None:
    first = draft_claim(store, clinic, [("Surgery", "1000.00")], annual_limit="700.00")
    policy_id = int(first["claim"]["policy_id"])  # type: ignore[index]
    first_id = int(first["claim"]["id"])  # type: ignore[index]
    attach_required(store, first_id)
    submitted = submit_claim(
        store, actor=ACTOR, claim_id=first_id, submitted_at="2026-03-03T09:00:00Z"
    )
    assert submitted["eligible"] == "630.00"
    second_invoice = issued_invoice(store, clinic["owner_id"], [("Bandage", "200.00")])
    second = create_claim(
        store,
        actor=ACTOR,
        policy_id=policy_id,
        invoice_ids=(second_invoice,),
        incident_on="2026-04-01",
        description="follow-up",
    )
    # Deductible is spent; excess 25, 80% then 90% would give 126.00,
    # but only 70.00 of annual limit remains after reserving 630.00.
    assert second["claim"]["deductible_applied_cents"] == 0  # type: ignore[index]
    assert second["claim"]["eligible"] == "70.00"  # type: ignore[index]
    third_invoice = issued_invoice(store, clinic["owner_id"], [("X-ray", "50.00")])
    third = create_claim(
        store,
        actor=ACTOR,
        policy_id=policy_id,
        invoice_ids=(third_invoice,),
        incident_on="2026-05-01",
        description="imaging",
    )
    # Drafts reserve nothing, so the third draft still sees 70.00.
    assert third["claim"]["eligible"] == "18.00"  # type: ignore[index]


@pytest.mark.parametrize(
    ("policy", "eligible_cents"),
    [
        ({"coverage_percent": 33, "deductible": "0", "excess": "0", "copay_percent": 0}, 330),
        ({"coverage_percent": 100, "deductible": "0", "excess": "0", "copay_percent": 33}, 670),
        ({"coverage_percent": 100, "deductible": "20.00", "excess": "0", "copay_percent": 0}, 0),
    ],
)
def test_percentage_floor_rounding_and_deductible_floor(
    store: Store, clinic: dict[str, int], policy: dict[str, object], eligible_cents: int
) -> None:
    detail = draft_claim(store, clinic, [("Consult", "10.01")], **policy)
    assert detail["claim"]["eligible_cents"] == eligible_cents  # type: ignore[index]


def test_diagnosis_code_exclusion_excludes_every_line(store: Store, clinic: dict[str, int]) -> None:
    detail = make_policy(store, clinic)
    invoice_id = issued_invoice(store, clinic["owner_id"], [("Insulin", "80.00")])
    claim = create_claim(
        store,
        actor=ACTOR,
        policy_id=int(detail["policy"]["id"]),  # type: ignore[index]
        invoice_ids=(invoice_id,),
        incident_on="2026-03-01",
        description="diabetes care",
        diagnosis_code="e11",
    )
    assert claim["claim"]["excluded"] == "80.00"  # type: ignore[index]
    assert claim["claim"]["eligible_cents"] == 0  # type: ignore[index]
    assert claim["lines"][0]["exclusion_reason"] == "diagnosis E11 is excluded"  # type: ignore[index]


def test_claim_creation_refusals(store: Store, clinic: dict[str, int]) -> None:
    detail = make_policy(store, clinic)
    policy_id = int(detail["policy"]["id"])  # type: ignore[index]
    draft = create_invoice(store, actor=ACTOR, owner_id=clinic["owner_id"])
    add_invoice_line(
        store, actor=ACTOR, invoice_id=int(draft["id"]), description="Surgery", unit_price="10.00"
    )
    with pytest.raises(InvalidStateError, match="claims need an issued invoice"):
        create_claim(
            store,
            actor=ACTOR,
            policy_id=policy_id,
            invoice_ids=(int(draft["id"]),),
            incident_on="2026-03-01",
            description="x",
        )
    other = create_owner(store, actor=ACTOR, full_name="Bo", email="bo@example.com")
    foreign = issued_invoice(store, int(other["id"]), [("Surgery", "10.00")])
    with pytest.raises(ValidationError, match="different owner"):
        create_claim(
            store,
            actor=ACTOR,
            policy_id=policy_id,
            invoice_ids=(foreign,),
            incident_on="2026-03-01",
            description="x",
        )
    own = issued_invoice(store, clinic["owner_id"], [("Surgery", "10.00")])
    with pytest.raises(ValidationError, match="outside the policy period"):
        create_claim(
            store,
            actor=ACTOR,
            policy_id=policy_id,
            invoice_ids=(own,),
            incident_on="2027-01-01",
            description="x",
        )
    create_claim(
        store,
        actor=ACTOR,
        policy_id=policy_id,
        invoice_ids=(own,),
        incident_on="2026-03-01",
        description="x",
    )
    with pytest.raises(ConflictError, match="already on a claim"):
        create_claim(
            store,
            actor=ACTOR,
            policy_id=policy_id,
            invoice_ids=(own,),
            incident_on="2026-03-02",
            description="again",
        )
    with pytest.raises(ValidationError, match="each invoice id once"):
        create_claim(
            store,
            actor=ACTOR,
            policy_id=policy_id,
            invoice_ids=(),
            incident_on="2026-03-01",
            description="x",
        )


def test_checklist_gate_and_lifecycle_transitions(store: Store, clinic: dict[str, int]) -> None:
    detail = draft_claim(store, clinic, [("Surgery", "1000.00")])
    claim_id = int(detail["claim"]["id"])  # type: ignore[index]
    assert detail["checklist"]["missing"] == ["invoice", "clinical_notes"]  # type: ignore[index]
    with pytest.raises(InvalidStateError, match="missing document"):
        submit_claim(store, actor=ACTOR, claim_id=claim_id)
    with pytest.raises(InvalidStateError, match="only submitted"):
        review_claim(store, actor=MANAGER, claim_id=claim_id)
    attach_required(store, claim_id)
    with pytest.raises(ConflictError, match="already has invoice"):
        add_document(
            store,
            actor=ACTOR,
            claim_id=claim_id,
            kind="invoice",
            reference="invoice-1",
            received_on="2026-03-02",
        )
    submit_claim(store, actor=ACTOR, claim_id=claim_id, submitted_at="2026-03-03T09:00:00Z")
    with pytest.raises(InvalidStateError, match="only drafts submit"):
        submit_claim(store, actor=ACTOR, claim_id=claim_id)
    with pytest.raises(InvalidStateError, match="decisions need"):
        decide_claim(store, actor=MANAGER, claim_id=claim_id, approved="630.00")
    review_claim(store, actor=MANAGER, claim_id=claim_id)
    with pytest.raises(InvalidStateError, match="segregation of duties"):
        decide_claim(store, actor=ACTOR, claim_id=claim_id, approved="630.00")
    with pytest.raises(ValidationError, match="exceeds the eligible"):
        decide_claim(store, actor=MANAGER, claim_id=claim_id, approved="630.01")
    decided = decide_claim(
        store,
        actor=MANAGER,
        claim_id=claim_id,
        approved="600.00",
        denial_reason="one item not covered",
        decided_at="2026-03-13T09:00:00Z",
    )
    assert decided["status"] == "partially_approved"
    assert decided["outstanding_approved_cents"] == 60000
    with pytest.raises(InvalidStateError, match="documents are closed"):
        add_document(
            store,
            actor=ACTOR,
            claim_id=claim_id,
            kind="other",
            reference="late",
            received_on="2026-03-14",
        )
    with pytest.raises(InvalidStateError, match="only denied or paid"):
        close_claim(store, actor=MANAGER, claim_id=claim_id)
    assert [row["id"] for row in list_claims(store, status="partially_approved")] == [claim_id]
    assert claim_detail(store, claim_id)["checklist"]["missing"] == []


def test_denial_requires_reason_and_closes(store: Store, clinic: dict[str, int]) -> None:
    detail = draft_claim(store, clinic, [("Surgery", "100.00")])
    claim_id = int(detail["claim"]["id"])  # type: ignore[index]
    attach_required(store, claim_id)
    submit_claim(store, actor=ACTOR, claim_id=claim_id, submitted_at="2026-03-03T09:00:00Z")
    review_claim(store, actor=MANAGER, claim_id=claim_id)
    with pytest.raises(ValidationError, match="denial reason"):
        decide_claim(store, actor=MANAGER, claim_id=claim_id, approved="0")
    denied = decide_claim(
        store,
        actor=MANAGER,
        claim_id=claim_id,
        approved="0",
        denial_reason="pre-existing condition",
    )
    assert denied["status"] == "denied" and denied["approved"] == "0.00"
    assert close_claim(store, actor=MANAGER, claim_id=claim_id)["status"] == "closed"


def test_more_claim_refusals(store: Store, clinic: dict[str, int]) -> None:
    from vetora.insurance import deactivate_insurer, set_policy_status
    from vetora.claims import list_claims as _list

    detail = draft_claim(store, clinic, [("Surgery", "100.00")])
    claim_id = int(detail["claim"]["id"])  # type: ignore[index]
    policy_id = int(detail["claim"]["policy_id"])  # type: ignore[index]
    insurer_id = int(detail["claim"]["insurer_id"])  # type: ignore[index]
    with pytest.raises(ValidationError, match="limit must be positive"):
        _list(store, limit=0)
    attach_required(store, claim_id)
    with pytest.raises(ValidationError, match="before the incident"):
        submit_claim(store, actor=ACTOR, claim_id=claim_id, submitted_at="2026-02-01T09:00:00Z")
    set_policy_status(store, actor=ACTOR, policy_id=policy_id, status="cancelled", reason="fraud")
    with pytest.raises(InvalidStateError, match="cancelled; claim cannot submit"):
        submit_claim(store, actor=ACTOR, claim_id=claim_id)
    invoice_id = issued_invoice(store, clinic["owner_id"], [("X-ray", "10.00")])
    with pytest.raises(InvalidStateError, match="cancelled; no new claims"):
        create_claim(
            store,
            actor=ACTOR,
            policy_id=policy_id,
            invoice_ids=(invoice_id,),
            incident_on="2026-03-01",
            description="x",
        )
    # A submitted claim blocks insurer deactivation.
    other = draft_claim(
        store, clinic, [("Surgery", "100.00")], policy_number="PC-101", insurer_name="AnimalShield"
    )
    other_id = int(other["claim"]["id"])  # type: ignore[index]
    attach_required(store, other_id)
    submit_claim(store, actor=ACTOR, claim_id=other_id, submitted_at="2026-03-03T09:00:00Z")
    with pytest.raises(InvalidStateError, match="open claim"):
        deactivate_insurer(store, actor=ACTOR, insurer_id=int(other["claim"]["insurer_id"]))  # type: ignore[index]
    review_claim(store, actor=MANAGER, claim_id=other_id)
    with pytest.raises(ValidationError, match="must not be negative"):
        decide_claim(store, actor=MANAGER, claim_id=other_id, approved="-1.00")
    with pytest.raises(ValidationError, match="before submission"):
        decide_claim(
            store,
            actor=MANAGER,
            claim_id=other_id,
            approved="1.00",
            decided_at="2026-03-01T09:00:00Z",
        )
    assert insurer_id >= 1
