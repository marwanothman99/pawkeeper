"""Identity bundle import: branches, owners, animals, staff.

Duplicate rules live with each handler: natural-key match with the
same identity fields skips and maps the existing row; a match that
disagrees is a conflict failure, never a silent overwrite.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pawkeeper.branches import create_branch
from pawkeeper.bundle_profile import extension_value
from pawkeeper.errors import ConflictError, ValidationError
from pawkeeper.registry import create_animal, create_owner, create_staff

if TYPE_CHECKING:
    from pawkeeper.bundle_import import _Importer


def text_name(resource: dict[str, Any]) -> str:
    names = resource.get("name")
    if isinstance(names, list) and names and isinstance(names[0], dict):
        text = names[0].get("text")
        if isinstance(text, str) and text.strip():
            return text
    raise ValidationError(f"{resource['resourceType']} name must carry a text value")


def telecom(resource: dict[str, Any], system: str) -> str | None:
    for item in resource.get("telecom", []):
        if isinstance(item, dict) and item.get("system") == system:
            value = item.get("value")
            return value if isinstance(value, str) else None
    return None


def address(resource: dict[str, Any]) -> str | None:
    addresses = resource.get("address")
    if isinstance(addresses, list) and addresses and isinstance(addresses[0], dict):
        text = addresses[0].get("text")
        return text if isinstance(text, str) else None
    return None


def ref(value: Any) -> str:
    if isinstance(value, dict) and isinstance(value.get("reference"), str):
        return str(value["reference"])
    raise ValidationError(f"expected a reference object, got {value!r}")

    # Each handler returns ("imported"|"skipped", new_id).


def import_organisation(imp: _Importer, resource: dict[str, Any]) -> tuple[str, int]:
    if extension_value(resource, "kind") != "branch":
        raise ValidationError("insurer organisations are exported for the record, not recreated")
    identifiers = resource.get("identifier") or []
    code = identifiers[0].get("value") if identifiers else None
    if not isinstance(code, str) or not code:
        raise ValidationError("branch Organization must carry its code identifier")
    found = imp.existing("SELECT id, name FROM branches WHERE code = ?", (code.upper(),))
    if found is not None:
        if found["name"] != resource["name"]:
            raise ConflictError(
                f"branch {code} already exists with a different name"
                f" ({found['name']!r} != {resource['name']!r})"
            )
        return "skipped", int(found["id"])
    created = create_branch(
        imp.store,
        actor=imp.actor,
        code=code,
        name=str(resource["name"]),
        address=address(resource),
        timezone=str(extension_value(resource, "timezone") or "UTC"),
        status=str(extension_value(resource, "branch-status") or "active"),
    )
    return "imported", int(created["id"])


def import_owner(imp: _Importer, resource: dict[str, Any]) -> tuple[str, int]:
    email = telecom(resource, "email")
    if not email:
        raise ValidationError("RelatedPerson must carry an email telecom")
    name = text_name(resource)
    found = imp.existing("SELECT id, full_name FROM owners WHERE email = ?", (email.lower(),))
    if found is not None:
        if found["full_name"] != name:
            raise ConflictError(f"owner email {email} already exists under another name")
        return "skipped", int(found["id"])
    created = create_owner(
        imp.store,
        actor=imp.actor,
        full_name=name,
        email=email,
        phone=telecom(resource, "phone"),
        address=address(resource),
    )
    return "imported", int(created["id"])


def import_patient(imp: _Importer, resource: dict[str, Any]) -> tuple[str, int]:
    links = resource.get("link") or []
    if not links:
        raise ValidationError("Patient must link to its owner RelatedPerson")
    owner_id = imp.mapped(ref(links[0].get("other")))
    chip = None
    for identifier in resource.get("identifier", []):
        if identifier.get("system") == "urn:pawkeeper:microchip":
            chip = identifier.get("value")
    name = text_name(resource)
    species = extension_value(resource, "species")
    if chip:
        found = imp.existing(
            "SELECT a.id, a.name, a.species, a.owner_id FROM animals a" " WHERE a.microchip = ?",
            (chip,),
        )
        if found is not None:
            if (
                found["name"] != name
                or found["species"] != species
                or int(found["owner_id"]) != owner_id
            ):
                raise ConflictError(f"microchip {chip} is already registered to a different animal")
            return "skipped", int(found["id"])
    created = create_animal(
        imp.store,
        actor=imp.actor,
        owner_id=owner_id,
        name=name,
        species=str(species or ""),
        breed=extension_value(resource, "breed"),
        sex=str(resource["gender"]),
        neutered=bool(extension_value(resource, "neutered")),
        birth_date=resource.get("birthDate"),
        microchip=chip,
        weight_grams=extension_value(resource, "weight-grams"),
    )
    return "imported", int(created["id"])


def import_practitioner(imp: _Importer, resource: dict[str, Any]) -> tuple[str, int]:
    email = telecom(resource, "email")
    if not email:
        raise ValidationError("Practitioner must carry an email telecom")
    name, role = text_name(resource), str(extension_value(resource, "role") or "")
    found = imp.existing("SELECT id, full_name, role FROM staff WHERE email = ?", (email.lower(),))
    if found is not None:
        if found["full_name"] != name or found["role"] != role:
            raise ConflictError(f"staff email {email} already exists with another identity")
        return "skipped", int(found["id"])
    branch_ref = extension_value(resource, "branch")
    branch_id = imp.mapped(ref(branch_ref)) if branch_ref else None
    created = create_staff(
        imp.store,
        actor=imp.actor,
        full_name=name,
        role=role,
        email=email,
        active=bool(resource.get("active", True)),
        branch=branch_id,
    )
    return "imported", int(created["id"])
