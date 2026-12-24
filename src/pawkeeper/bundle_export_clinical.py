"""Clinical bundle resources: conditions, immunisations, treatments,
lab observations and surgery vitals, read set-based per animal."""

from __future__ import annotations

import json

from pawkeeper.bundle_common import Candidate, build_resource, patient_ref, rows
from pawkeeper.bundle_profile import extension, full_url, reference
from pawkeeper.store import Store


def clinical_candidates(store: Store, animal_id: int) -> list[Candidate]:
    candidates: list[Candidate] = []
    diagnoses = rows(
        store,
        "SELECT d.*, v.started_at, s.branch_id FROM diagnoses d"
        " JOIN visits v ON v.id = d.visit_id JOIN staff s ON s.id = v.veterinarian_id"
        " WHERE v.animal_id = ? ORDER BY d.id",
        (animal_id,),
    )
    for diag in diagnoses:
        resource = build_resource(
            "Condition",
            diag["id"],
            clinicalStatus={"text": diag["status"]},
            severity={"text": diag["severity"]},
            code={"coding": [{"code": diag["code"]}], "text": diag["description"]},
            subject=patient_ref(animal_id),
            encounter={"reference": f"urn:pawkeeper:visit:{diag['visit_id']}"},
        )
        candidates.append(
            Candidate(
                resource, full_url("Condition", diag["id"]), diag["started_at"], diag["branch_id"]
            )
        )
    vaccinations = rows(
        store,
        "SELECT v.*, s.branch_id FROM vaccinations v"
        " JOIN staff s ON s.id = v.administered_by WHERE v.animal_id = ? ORDER BY v.id",
        (animal_id,),
    )
    for vacc in vaccinations:
        resource = build_resource(
            "Immunization",
            vacc["id"],
            status="completed",
            vaccineCode={"text": vacc["vaccine"]},
            patient=patient_ref(animal_id),
            encounter=(
                {"reference": f"urn:pawkeeper:visit:{vacc['visit_id']}"}
                if vacc["visit_id"] is not None
                else None
            ),
            occurrenceDateTime=vacc["administered_on"],
            lotNumber=vacc["batch"],
            performer=[{"actor": reference("Practitioner", vacc["administered_by"])}],
            extension=[extension("due-on", vacc["due_on"])],
        )
        candidates.append(
            Candidate(
                resource,
                full_url("Immunization", vacc["id"]),
                vacc["administered_on"],
                vacc["branch_id"],
            )
        )
    treatments = rows(
        store,
        "SELECT t.*, s.branch_id FROM treatments t JOIN visits v ON v.id = t.visit_id"
        " JOIN staff s ON s.id = v.veterinarian_id WHERE v.animal_id = ? ORDER BY t.id",
        (animal_id,),
    )
    for treat in treatments:
        ext = [
            extension("treatment-kind", treat["kind"]),
            extension("pawkeeper-status", treat["status"]),
        ]
        if treat["price_code"]:
            ext.append(extension("price-code", treat["price_code"]))
        if treat["performed_by"] is not None:
            ext.append(extension("performed-by", reference("Practitioner", treat["performed_by"])))
        if treat["performed_at"]:
            ext.append(extension("performed-at", treat["performed_at"]))
        resource = build_resource(
            "MedicationRequest",
            treat["id"],
            status={"planned": "active", "done": "completed", "cancelled": "cancelled"}[
                treat["status"]
            ],
            intent="order",
            medicationCodeableConcept={"text": treat["description"]},
            subject=patient_ref(animal_id),
            encounter={"reference": f"urn:pawkeeper:visit:{treat['visit_id']}"},
            authoredOn=treat["created_at"],
            dosageInstruction=[{"text": treat["kind"]}],
            dispenseRequest={"quantity": {"value": treat["quantity"]}},
            extension=ext,
        )
        candidates.append(
            Candidate(
                resource,
                full_url("MedicationRequest", treat["id"]),
                treat["created_at"],
                treat["branch_id"],
            )
        )
    return candidates


def observation_candidates(store: Store, animal_id: int) -> list[Candidate]:
    candidates: list[Candidate] = []
    results = rows(
        store,
        "SELECT r.*, o.test_name, o.sample_type, o.priority, o.status AS order_status,"
        " o.ordered_by, o.ordered_at, o.collected_at, o.visit_id, s.branch_id"
        " FROM lab_results r JOIN lab_orders o ON o.id = r.order_id"
        " JOIN staff s ON s.id = o.ordered_by WHERE o.animal_id = ? ORDER BY r.id",
        (animal_id,),
    )
    for result in results:
        order = {
            "test_name": result["test_name"],
            "sample_type": result["sample_type"],
            "priority": result["priority"],
            "status": result["order_status"],
            "ordered_at": result["ordered_at"],
            "collected_at": result["collected_at"],
        }
        resource = build_resource(
            "Observation",
            result["id"],
            status="final",
            category=[{"text": "laboratory"}],
            code={"text": result["analyte"]},
            subject=patient_ref(animal_id),
            encounter=(
                {"reference": f"urn:pawkeeper:visit:{result['visit_id']}"}
                if result["visit_id"] is not None
                else None
            ),
            effectiveDateTime=result["resulted_at"],
            valueString=result["value_text"],
            valueQuantity=(
                {"value": result["numeric_value"], "unit": result["unit"]}
                if result["numeric_value"] is not None
                else None
            ),
            referenceRange=(
                [
                    {
                        "low": {"value": result["reference_low"], "unit": result["unit"]},
                        "high": {"value": result["reference_high"], "unit": result["unit"]},
                    }
                ]
                if result["reference_low"] is not None or result["reference_high"] is not None
                else None
            ),
            interpretation=[{"text": result["flag"]}],
            performer=[reference("Practitioner", result["resulted_by"])],
            extension=[
                extension("kind", "lab-result"),
                extension("lab-order", json.dumps(order, sort_keys=True)),
                extension("performed-by", reference("Practitioner", result["ordered_by"])),
            ],
        )
        candidates.append(
            Candidate(
                resource,
                f"urn:pawkeeper:lab-result:{result['id']}",
                result["resulted_at"],
                result["branch_id"],
            )
        )
    vitals = rows(
        store,
        "SELECT v.*, r.branch_id FROM surgery_vitals v"
        " JOIN surgery_cases c ON c.id = v.case_id"
        " JOIN rooms r ON r.id = c.theatre_room_id WHERE c.animal_id = ? ORDER BY v.id",
        (animal_id,),
    )
    measures = (
        ("heart_rate_bpm", "heart rate", "bpm"),
        ("respiratory_rate", "respiratory rate", "/min"),
        ("spo2_percent", "SpO2", "%"),
        ("systolic_bp", "systolic BP", "mmHg"),
        ("diastolic_bp", "diastolic BP", "mmHg"),
    )
    for vital in vitals:
        components = [
            {"code": {"text": label}, "valueQuantity": {"value": vital[field], "unit": unit}}
            for field, label, unit in measures
            if vital[field] is not None
        ]
        if vital["temperature_c_tenths"] is not None:
            components.append(
                {
                    "code": {"text": "temperature"},
                    "valueQuantity": {
                        "value": vital["temperature_c_tenths"] / 10,
                        "unit": "Cel",
                    },
                }
            )
        resource = build_resource(
            "Observation",
            1000000 + vital["id"],
            status="final",
            category=[{"text": "vital-signs"}],
            code={"text": "surgery vitals"},
            subject=patient_ref(animal_id),
            encounter={"reference": f"urn:pawkeeper:surgery:{vital['case_id']}"},
            effectiveDateTime=vital["recorded_at"],
            component=components,
            extension=[
                extension("kind", "surgery-vitals"),
                extension("recorded-by", vital["recorded_by"]),
            ],
        )
        candidates.append(
            Candidate(
                resource,
                f"urn:pawkeeper:vitals:{vital['id']}",
                vital["recorded_at"],
                vital["branch_id"],
            )
        )
    return candidates
