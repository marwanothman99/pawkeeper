"""Dispensing and finance bundle resources: medication dispensing,
coverage, invoices and claims, with money as integer-cent extensions
so no float ever carries an amount."""

from __future__ import annotations

import json
from typing import Any

from pawkeeper.bundle_common import Candidate, build_resource, patient_ref, period, rows
from pawkeeper.bundle_profile import extension, full_url, reference
from pawkeeper.store import Store


def finance_candidates(store: Store, animal: dict[str, Any]) -> list[Candidate]:
    animal_id = animal["id"]
    candidates: list[Candidate] = []
    movements = rows(
        store,
        "SELECT m.*, b.branch_id, b.lot, med.name AS medicine_name, med.unit, med.sku"
        " FROM stock_movements m JOIN medicine_batches b ON b.id = m.batch_id"
        " JOIN medicines med ON med.id = b.medicine_id"
        " WHERE m.animal_id = ? AND m.kind = 'dispense' ORDER BY m.id",
        (animal_id,),
    )
    for move in movements:
        ext = [
            extension("actor", move["actor"]),
            extension("lot", move["lot"]),
            extension("branch", reference("Organization", move["branch_id"])),
        ]
        if move["witness"]:
            ext.append(extension("witness", move["witness"]))
        if move["reason"]:
            ext.append(extension("reason", move["reason"]))
        resource = build_resource(
            "MedicationDispense",
            move["id"],
            status="completed",
            medicationCodeableConcept={
                "coding": [{"code": move["sku"]}],
                "text": move["medicine_name"],
            },
            subject=patient_ref(animal_id),
            context=(
                {"reference": f"urn:pawkeeper:visit:{move['visit_id']}"}
                if move["visit_id"] is not None
                else None
            ),
            quantity={"value": abs(move["quantity_delta"]), "unit": move["unit"]},
            whenHandedOver=move["created_at"],
            extension=ext,
        )
        candidates.append(
            Candidate(
                resource,
                full_url("MedicationDispense", move["id"]),
                move["created_at"],
                move["branch_id"],
            )
        )
    policies = rows(store, "SELECT * FROM policies WHERE animal_id = ? ORDER BY id", (animal_id,))
    for policy in policies:
        resource = build_resource(
            "Coverage",
            policy["id"],
            status=policy["status"],
            subscriber=reference("RelatedPerson", animal["owner_id"]),
            beneficiary=patient_ref(animal_id),
            payor=[{"reference": f"urn:pawkeeper:insurer:{policy['insurer_id']}"}],
            period=period(policy["starts_on"], policy["ends_on"]),
            extension=[
                extension("policy-number", policy["policy_number"]),
                extension("coverage-percent", int(policy["coverage_percent"])),
                extension("annual-limit-cents", int(policy["annual_limit_cents"])),
                extension("deductible-cents", int(policy["deductible_cents"])),
                extension("excess-cents", int(policy["excess_cents"])),
                extension("copay-percent", int(policy["copay_percent"])),
                extension("pawkeeper-status", policy["status"]),
            ],
        )
        candidates.append(
            Candidate(resource, full_url("Coverage", policy["id"]), policy["starts_on"], None)
        )
    invoices = rows(
        store,
        "SELECT i.*, t.status AS derived_status, t.total_cents, s.branch_id FROM invoices i"
        " JOIN invoice_totals t ON t.id = i.id"
        " LEFT JOIN visits v ON v.id = i.visit_id"
        " LEFT JOIN staff s ON s.id = v.veterinarian_id"
        " WHERE v.animal_id = ?"
        "    OR i.appointment_id IN (SELECT id FROM appointments WHERE animal_id = ?)"
        "    OR i.surgery_case_id IN (SELECT id FROM surgery_cases WHERE animal_id = ?)"
        "    OR i.boarding_stay_id IN (SELECT id FROM boarding_stays WHERE animal_id = ?)"
        " ORDER BY i.id",
        (animal_id, animal_id, animal_id, animal_id),
    )
    lines = rows(
        store,
        "SELECT * FROM invoice_lines WHERE invoice_id IN"
        " (SELECT value FROM json_each(?)) ORDER BY invoice_id, id",
        (json.dumps([invoice["id"] for invoice in invoices]),),
    )
    by_invoice: dict[int, list[dict[str, Any]]] = {}
    for line in lines:
        by_invoice.setdefault(line["invoice_id"], []).append(line)
    for invoice in invoices:
        ext = [
            extension("discount-cents", int(invoice["discount_cents"])),
            extension("tax-rate-bps", int(invoice["tax_rate_bps"])),
            extension("total-cents", int(invoice["total_cents"])),
            extension("pawkeeper-status", invoice["derived_status"]),
        ]
        if invoice["issued_by"]:
            ext.append(extension("issued-by", invoice["issued_by"]))
        if invoice["visit_id"] is not None:
            ext.append(
                extension("encounter", {"reference": f"urn:pawkeeper:visit:{invoice['visit_id']}"})
            )
        resource = build_resource(
            "Invoice",
            invoice["id"],
            status=invoice["derived_status"],
            subject=patient_ref(animal_id),
            account=reference("RelatedPerson", animal["owner_id"]),
            date=invoice["created_at"],
            lineItem=[
                {
                    "description": line["description"],
                    "quantity": line["quantity"],
                    "unit_cents": line["unit_cents"],
                    "price_code": line["price_code"],
                }
                for line in by_invoice.get(invoice["id"], [])
            ],
            extension=ext,
        )
        candidates.append(
            Candidate(
                resource,
                full_url("Invoice", invoice["id"]),
                invoice["created_at"],
                invoice["branch_id"],
            )
        )
    claims = rows(
        store,
        "SELECT c.*, p.animal_id, p.insurer_id FROM claims c"
        " JOIN policies p ON p.id = c.policy_id"
        " WHERE p.animal_id = ? ORDER BY c.id",
        (animal_id,),
    )
    claim_lines = rows(
        store,
        "SELECT * FROM claim_lines WHERE claim_id IN"
        " (SELECT value FROM json_each(?)) ORDER BY claim_id, id",
        (json.dumps([claim["id"] for claim in claims]),),
    )
    by_claim: dict[int, list[dict[str, Any]]] = {}
    for line in claim_lines:
        by_claim.setdefault(line["claim_id"], []).append(line)
    for claim in claims:
        ext = [
            extension("coverage", reference("Coverage", claim["policy_id"])),
            extension("incident-on", claim["incident_on"]),
            extension("claimed-cents", int(claim["claimed_cents"])),
            extension("eligible-cents", int(claim["eligible_cents"])),
            extension("pawkeeper-status", claim["status"]),
        ]
        if claim["diagnosis_code"]:
            ext.append(extension("diagnosis-code", claim["diagnosis_code"]))
        if claim["approved_cents"] is not None:
            ext.append(extension("approved-cents", int(claim["approved_cents"])))
        if claim["visit_id"] is not None:
            ext.append(
                extension("encounter", {"reference": f"urn:pawkeeper:visit:{claim['visit_id']}"})
            )
        resource = build_resource(
            "Claim",
            claim["id"],
            status=claim["status"],
            patient=patient_ref(animal_id),
            insurer={"reference": f"urn:pawkeeper:insurer:{claim['insurer_id']}"},
            created=claim["created_at"],
            item=[
                {
                    "description": line["description"],
                    "amount_cents": line["amount_cents"],
                    "eligible_cents": line["eligible_cents"],
                }
                for line in by_claim.get(claim["id"], [])
            ],
            extension=ext,
        )
        candidates.append(
            Candidate(resource, full_url("Claim", claim["id"]), claim["created_at"], None)
        )
    return candidates
