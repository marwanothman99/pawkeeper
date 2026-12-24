"""Animal bundle export: one animal's record as a profile bundle.

Reads are batched - one set-based query per table for the animal,
never a query per row - and the output is deterministic: stable
``urn:pawkeeper:`` identities, entries in profile type order, no export
timestamp, so the same database exports byte-identically twice.
``--since`` filters dated clinical/financial resources; ``--branch``
keeps only resources attributable to that branch (encounter site,
staff home branch, dispensing branch). Identity resources (patient,
owner, and any practitioner/organisation still referenced) always
travel, so every reference resolves inside the bundle.
"""

from __future__ import annotations

import json
from typing import Any

from pawkeeper.branches import branch_filter_id
from pawkeeper.bundle_common import (
    Candidate,
    build_resource,
    close_bundle,
    official_name,
    patient_ref,
    period,
    rows,
    telecom,
)
from pawkeeper.bundle_export_clinical import clinical_candidates, observation_candidates
from pawkeeper.bundle_export_finance import finance_candidates
from pawkeeper.bundle_profile import PROFILE_URL, TYPE_ORDER, extension, full_url, reference
from pawkeeper.errors import NotFoundError
from pawkeeper.store import Store
from pawkeeper.validation import parse_instant, require_positive_id


def _identity(store: Store, animal: dict[str, Any]) -> list[Candidate]:
    owner = rows(store, "SELECT * FROM owners WHERE id = ?", (animal["owner_id"],))[0]
    patient_ext = [
        extension("species", animal["species"]),
        extension("neutered", bool(animal["neutered"])),
    ]
    if animal["breed"]:
        patient_ext.append(extension("breed", animal["breed"]))
    if animal["weight_grams"] is not None:
        patient_ext.append(extension("weight-grams", int(animal["weight_grams"])))
    patient = build_resource(
        "Patient",
        animal["id"],
        identifier=(
            [{"system": "urn:pawkeeper:microchip", "value": animal["microchip"]}]
            if animal["microchip"]
            else None
        ),
        active=True,
        name=official_name(animal["name"]),
        gender=animal["sex"],
        birthDate=animal["birth_date"],
        link=[{"other": reference("RelatedPerson", owner["id"]), "type": "seealso"}],
        extension=patient_ext,
    )
    related = build_resource(
        "RelatedPerson",
        owner["id"],
        patient=reference("Patient", animal["id"]),
        name=official_name(owner["full_name"]),
        telecom=telecom(owner["email"], owner["phone"]),
        address=[{"text": owner["address"]}] if owner["address"] else None,
    )
    return [
        Candidate(patient, full_url("Patient", animal["id"]), None, None, keep=True),
        Candidate(related, full_url("RelatedPerson", owner["id"]), None, None, keep=True),
    ]


def _organisations_and_staff(store: Store, animal_id: int) -> list[Candidate]:
    branches = rows(store, "SELECT * FROM branches ORDER BY id", ())
    insurers = rows(
        store,
        "SELECT DISTINCT i.* FROM insurers i JOIN policies p ON p.insurer_id = i.id"
        " WHERE p.animal_id = ? ORDER BY i.id",
        (animal_id,),
    )
    staff = rows(store, "SELECT * FROM staff ORDER BY id", ())
    candidates = []
    for branch in branches:
        resource = build_resource(
            "Organization",
            branch["id"],
            identifier=[{"system": "urn:pawkeeper:branch-code", "value": branch["code"]}],
            active=branch["status"] == "active",
            name=branch["name"],
            address=[{"text": branch["address"]}] if branch["address"] else None,
            extension=[
                extension("kind", "branch"),
                extension("timezone", branch["timezone"]),
                extension("branch-status", branch["status"]),
                extension("is-main", bool(branch["is_main"])),
            ],
        )
        candidates.append(
            Candidate(resource, full_url("Organization", branch["id"]), None, branch["id"])
        )
    for insurer in insurers:
        resource = build_resource(
            "Organization",
            1000000 + insurer["id"],
            active=bool(insurer["active"]),
            name=insurer["name"],
            extension=[extension("kind", "insurer")],
        )
        # Insurer organisations share the type but not the identity
        # space of branches; the offset keeps urns collision-free and
        # the kind extension says which is which.
        url = f"urn:pawkeeper:insurer:{insurer['id']}"
        candidates.append(Candidate(resource, url, None, None))
    for member in staff:
        resource = build_resource(
            "Practitioner",
            member["id"],
            active=bool(member["active"]),
            name=official_name(member["full_name"]),
            telecom=telecom(member["email"]),
            extension=[
                extension("role", member["role"]),
                extension("branch", reference("Organization", member["branch_id"])),
            ],
        )
        candidates.append(
            Candidate(resource, full_url("Practitioner", member["id"]), None, member["branch_id"])
        )
    return candidates


def _encounters(store: Store, animal_id: int) -> list[Candidate]:
    candidates: list[Candidate] = []
    visits = rows(
        store,
        "SELECT v.*, s.branch_id FROM visits v JOIN staff s ON s.id = v.veterinarian_id"
        " WHERE v.animal_id = ? ORDER BY v.id",
        (animal_id,),
    )
    for visit in visits:
        ext = [extension("kind", "visit"), extension("pawkeeper-status", visit["status"])]
        if visit["appointment_id"] is not None:
            ext.append(extension("appointment", reference("Encounter", visit["appointment_id"])))
        if visit["weight_grams"] is not None:
            ext.append(extension("weight-grams", int(visit["weight_grams"])))
        resource = build_resource(
            "Encounter",
            visit["id"],
            status="finished" if visit["status"] == "closed" else "in-progress",
            **{"class": {"code": "visit"}},
            subject=patient_ref(animal_id),
            participant=[{"individual": reference("Practitioner", visit["veterinarian_id"])}],
            period=period(visit["started_at"], visit["ended_at"]),
            reasonCode=[{"text": visit["presenting_complaint"]}],
            serviceProvider=reference("Organization", visit["branch_id"]),
            note=[{"text": visit["notes"]}] if visit["notes"] else None,
            extension=ext,
        )
        candidates.append(
            Candidate(
                resource,
                f"urn:pawkeeper:visit:{visit['id']}",
                visit["started_at"],
                visit["branch_id"],
            )
        )
    appointments = rows(
        store,
        "SELECT a.*, r.branch_id, r.name AS room_name FROM appointments a"
        " JOIN rooms r ON r.id = a.room_id WHERE a.animal_id = ? ORDER BY a.id",
        (animal_id,),
    )
    for appt in appointments:
        resource = build_resource(
            "Encounter",
            1000000 + appt["id"],
            status=appt["status"],
            **{"class": {"code": "appointment"}},
            subject=patient_ref(animal_id),
            participant=[{"individual": reference("Practitioner", appt["veterinarian_id"])}],
            period=period(appt["starts_at"], appt["ends_at"]),
            reasonCode=[{"text": appt["reason"]}],
            serviceProvider=reference("Organization", appt["branch_id"]),
            extension=[
                extension("kind", "appointment"),
                extension("pawkeeper-status", appt["status"]),
                extension("reason", appt["room_name"]),
            ],
        )
        candidates.append(
            Candidate(
                resource,
                f"urn:pawkeeper:appointment:{appt['id']}",
                appt["starts_at"],
                appt["branch_id"],
            )
        )
    cases = rows(
        store,
        "SELECT c.*, r.branch_id, p.code AS procedure_code FROM surgery_cases c"
        " JOIN rooms r ON r.id = c.theatre_room_id"
        " JOIN surgery_procedures p ON p.id = c.procedure_id"
        " WHERE c.animal_id = ? ORDER BY c.id",
        (animal_id,),
    )
    for case in cases:
        ext = [
            extension("kind", "surgery"),
            extension("pawkeeper-status", case["status"]),
            extension("procedure-code", case["procedure_code"]),
        ]
        if case["outcome"]:
            ext.append(extension("outcome", case["outcome"]))
        resource = build_resource(
            "Encounter",
            2000000 + case["id"],
            status=case["status"],
            **{"class": {"code": "surgery"}},
            subject=patient_ref(animal_id),
            participant=[{"individual": reference("Practitioner", case["surgeon_id"])}],
            period=period(case["starts_at"], case["ends_at"]),
            serviceProvider=reference("Organization", case["branch_id"]),
            note=(
                [{"text": case["post_op_instructions"]}] if case["post_op_instructions"] else None
            ),
            extension=ext,
        )
        candidates.append(
            Candidate(
                resource,
                f"urn:pawkeeper:surgery:{case['id']}",
                case["starts_at"],
                case["branch_id"],
            )
        )
    return candidates


def export_bundle(
    store: Store,
    *,
    animal_id: int,
    since: str | None = None,
    branch: str | None = None,
) -> dict[str, Any]:
    """Build the profile bundle for one animal (see module docstring)."""
    require_positive_id(animal_id, field="animal id")
    found = rows(store, "SELECT * FROM animals WHERE id = ?", (animal_id,))
    if not found:
        raise NotFoundError(f"animal {animal_id} does not exist")
    animal = found[0]
    since_text = None
    if since is not None:
        since_text = parse_instant(since, field="since").strftime("%Y-%m-%dT%H:%M:%SZ")
    branch_id = branch_filter_id(store, branch)
    candidates = (
        _identity(store, animal)
        + _organisations_and_staff(store, animal_id)
        + _encounters(store, animal_id)
        + clinical_candidates(store, animal_id)
        + observation_candidates(store, animal_id)
        + finance_candidates(store, animal)
    )
    kept: list[Candidate] = []
    for candidate in candidates:
        if candidate.keep:
            kept.append(candidate)
            continue
        # Dated resources before the cutoff drop; undated identity
        # resources (staff, branches) are pruned by reference below.
        if (
            since_text
            and candidate.when
            and candidate.when < since_text[: len(candidate.when)]
            and candidate.resource["resourceType"] not in ("Organization", "Practitioner")
        ):
            continue
        if branch_id is not None and candidate.branch_id not in (None, branch_id):
            continue
        if (
            branch_id is not None
            and candidate.branch_id is None
            and candidate.resource["resourceType"] in ("Coverage", "Claim")
        ):
            continue
        kept.append(candidate)
    kept = close_bundle(kept)
    order = {kind: index for index, kind in enumerate(TYPE_ORDER)}
    kept.sort(key=lambda c: (order[c.resource["resourceType"]], c.url))
    return {
        "resourceType": "Bundle",
        "id": f"urn:pawkeeper:bundle:animal:{animal_id}",
        "meta": {"profile": [PROFILE_URL]},
        "type": "collection",
        "total": len(kept),
        "entry": [{"fullUrl": c.url, "resource": c.resource} for c in kept],
    }


def bundle_text(bundle: dict[str, Any]) -> str:
    """Deterministic serialisation: sorted keys, fixed indent, newline."""
    return json.dumps(bundle, indent=2, sort_keys=True) + "\n"
