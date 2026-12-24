"""Clinical bundle import: visits' conditions, immunisations, lab
observations and treatments, through the domain creators so every
clinical rule (open-visit edits, booster intervals, lab flagging)
applies to imported records exactly as to typed-in ones."""

from __future__ import annotations

import json
from datetime import date
from typing import TYPE_CHECKING, Any

from pawkeeper.bundle_import_identity import ref
from pawkeeper.bundle_profile import extension_value
from pawkeeper.clinical import (
    add_diagnosis,
    add_treatment,
    set_diagnosis_status,
    set_treatment_status,
)
from pawkeeper.errors import ValidationError
from pawkeeper.lab import add_lab_result, collect_lab_sample, order_lab_test
from pawkeeper.vaccinations import record_vaccination

if TYPE_CHECKING:
    from pawkeeper.bundle_import import _Importer


def import_condition(imp: _Importer, resource: dict[str, Any]) -> tuple[str, int]:
    visit_id = imp.mapped(ref(resource["encounter"]))
    code = resource["code"]
    coding = code.get("coding") or []
    created = add_diagnosis(
        imp.store,
        actor=imp.actor,
        visit_id=visit_id,
        code=str(coding[0].get("code") if coding else ""),
        description=str(code.get("text") or ""),
        severity=str((resource.get("severity") or {}).get("text") or "moderate"),
    )
    status = str((resource.get("clinicalStatus") or {}).get("text") or "active")
    if status != "active":
        set_diagnosis_status(
            imp.store, actor=imp.actor, diagnosis_id=int(created["id"]), status=status
        )
    return "imported", int(created["id"])


def import_immunisation(imp: _Importer, resource: dict[str, Any]) -> tuple[str, int]:
    animal_id = imp.mapped(ref(resource["patient"]))
    performers = resource.get("performer") or []
    if not performers:
        raise ValidationError("Immunization must name its performer")
    staff_id = imp.mapped(ref(performers[0].get("actor")))
    vaccine = str((resource["vaccineCode"] or {}).get("text") or "")
    given = str(resource["occurrenceDateTime"])
    found = imp.existing(
        "SELECT id FROM vaccinations WHERE animal_id = ? AND vaccine = ?"
        " AND administered_on = ?",
        (animal_id, vaccine, given),
    )
    if found is not None:
        return "skipped", int(found["id"])
    due = extension_value(resource, "due-on")
    if not due:
        raise ValidationError("Immunization must carry the due-on extension")
    interval = (date.fromisoformat(str(due)) - date.fromisoformat(given)).days
    encounter = resource.get("encounter")
    created = record_vaccination(
        imp.store,
        actor=imp.actor,
        animal_id=animal_id,
        vaccine=vaccine,
        administered_on=given,
        interval_days=interval,
        administered_by=staff_id,
        batch=resource.get("lotNumber"),
        visit_id=imp.mapped(ref(encounter)) if encounter else None,
    )
    return "imported", int(created["id"])


def import_observation(imp: _Importer, resource: dict[str, Any]) -> tuple[str, int]:
    if extension_value(resource, "kind") != "lab-result":
        raise ValidationError("vitals observations are exported for the record, not recreated")
    animal_id = imp.mapped(ref(resource["subject"]))
    raw_order = extension_value(resource, "lab-order")
    try:
        order = json.loads(str(raw_order))
    except (TypeError, ValueError) as exc:
        raise ValidationError("lab Observation lab-order extension is not JSON") from exc
    ordered_by = imp.mapped(ref(extension_value(resource, "performed-by")))
    key = (str(order.get("test_name")), str(order.get("ordered_at")), ordered_by)
    order_id = imp.lab_orders.get(key)
    if order_id is None:
        found = imp.existing(
            "SELECT id FROM lab_orders WHERE animal_id = ? AND test_name = ?"
            " AND ordered_at = ? AND ordered_by = ?",
            (animal_id, key[0], key[1], ordered_by),
        )
        if found is not None:
            order_id = int(found["id"])
        else:
            encounter = resource.get("encounter")
            created_order = order_lab_test(
                imp.store,
                actor=imp.actor,
                animal_id=animal_id,
                test_name=key[0],
                sample_type=str(order.get("sample_type") or ""),
                ordered_by=ordered_by,
                visit_id=imp.mapped(ref(encounter)) if encounter else None,
                priority=str(order.get("priority") or "routine"),
                ordered_at=key[1],
            )
            order_id = int(created_order["id"])
            if order.get("collected_at") or order.get("status") in (
                "collected",
                "resulted",
            ):
                collect_lab_sample(
                    imp.store,
                    actor=imp.actor,
                    order_id=order_id,
                    collected_at=order.get("collected_at") or order.get("ordered_at"),
                )
        imp.lab_orders[key] = order_id
    analyte = str((resource["code"] or {}).get("text") or "")
    found = imp.existing(
        "SELECT id FROM lab_results WHERE order_id = ? AND analyte = ?",
        (order_id, analyte),
    )
    if found is not None:
        return "skipped", int(found["id"])
    quantity = resource.get("valueQuantity") or {}
    ranges = resource.get("referenceRange") or [{}]
    performers = resource.get("performer") or []
    if not performers:
        raise ValidationError("lab Observation must name its performer")
    flag = str(((resource.get("interpretation") or [{}])[0]).get("text") or "normal")
    created = add_lab_result(
        imp.store,
        actor=imp.actor,
        order_id=order_id,
        analyte=analyte,
        value=str(resource.get("valueString") or ""),
        resulted_by=imp.mapped(ref(performers[0])),
        numeric_value=quantity.get("value"),
        unit=quantity.get("unit"),
        reference_low=(ranges[0].get("low") or {}).get("value"),
        reference_high=(ranges[0].get("high") or {}).get("value"),
        abnormal=flag == "abnormal",
        resulted_at=str(resource["effectiveDateTime"]),
    )
    return "imported", int(created["id"])


def import_medication_request(imp: _Importer, resource: dict[str, Any]) -> tuple[str, int]:
    visit_id = imp.mapped(ref(resource["encounter"]))
    description = str((resource["medicationCodeableConcept"] or {}).get("text") or "")
    kind = str(extension_value(resource, "treatment-kind") or "other")
    found = imp.existing(
        "SELECT id FROM treatments WHERE visit_id = ? AND description = ? AND kind = ?",
        (visit_id, description, kind),
    )
    if found is not None:
        return "skipped", int(found["id"])
    quantity = ((resource.get("dispenseRequest") or {}).get("quantity") or {}).get("value", 1)
    created = add_treatment(
        imp.store,
        actor=imp.actor,
        visit_id=visit_id,
        kind=kind,
        description=description,
        quantity=int(quantity),
        price_code=extension_value(resource, "price-code"),
        recorded_at=resource.get("authoredOn"),
    )
    status = str(extension_value(resource, "pawkeeper-status") or "planned")
    if status != "planned":
        performed_by = extension_value(resource, "performed-by")
        set_treatment_status(
            imp.store,
            actor=imp.actor,
            treatment_id=int(created["id"]),
            status=status,
            performed_by=imp.mapped(ref(performed_by)) if performed_by else None,
            performed_at=extension_value(resource, "performed-at"),
        )
    return "imported", int(created["id"])
