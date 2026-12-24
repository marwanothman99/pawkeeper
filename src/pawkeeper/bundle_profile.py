"""The Pawkeeper animal-bundle profile: shape, validation, references.

This is a FHIR-R4-*inspired* JSON bundle profile, not a certified FHIR
implementation: resource names and reference style follow R4, but the
field set is the closed subset Pawkeeper exports and imports, extensions
carry the veterinary fields R4 has no home for, and no conformance
claim is made (see ``docs/interoperability.md``). Validation is
fail-closed - an unknown resource type, field, extension or dangling
reference refuses the bundle with a typed error instead of being
silently dropped on import.
"""

from __future__ import annotations

from typing import Any

from pawkeeper.errors import ValidationError

PROFILE_URL = "urn:pawkeeper:profile:animal-bundle:1"
EXTENSION_PREFIX = "urn:pawkeeper:extension:"

# Deterministic entry order: identity resources before the clinical
# and financial records that reference them, so an importer can create
# in entry order and a re-export of the same database is byte-equal.
TYPE_ORDER = (
    "Organization",
    "RelatedPerson",
    "Patient",
    "Practitioner",
    "Encounter",
    "Condition",
    "Immunization",
    "Observation",
    "MedicationRequest",
    "MedicationDispense",
    "Coverage",
    "Invoice",
    "Claim",
)

# Closed field set per resource type. Anything outside refuses.
FIELDS: dict[str, frozenset[str]] = {
    "Organization": frozenset(
        "resourceType id meta active address extension identifier name".split()
    ),
    "RelatedPerson": frozenset("resourceType id meta address name patient telecom".split()),
    "Patient": frozenset(
        "resourceType id meta active birthDate extension gender identifier link name".split()
    ),
    "Practitioner": frozenset("resourceType id meta active extension name telecom".split()),
    "Encounter": frozenset(
        "resourceType id meta class extension note participant period reasonCode "
        "serviceProvider status subject".split()
    ),
    "Condition": frozenset(
        "resourceType id meta clinicalStatus code encounter severity subject".split()
    ),
    "Immunization": frozenset(
        "resourceType id meta encounter extension lotNumber occurrenceDateTime "
        "patient performer status vaccineCode".split()
    ),
    "Observation": frozenset(
        "resourceType id meta category code component effectiveDateTime encounter "
        "extension interpretation performer referenceRange status subject "
        "valueQuantity valueString".split()
    ),
    "MedicationRequest": frozenset(
        "resourceType id meta authoredOn dispenseRequest dosageInstruction "
        "encounter extension intent medicationCodeableConcept status subject".split()
    ),
    "MedicationDispense": frozenset(
        "resourceType id meta context extension medicationCodeableConcept "
        "quantity status subject whenHandedOver".split()
    ),
    "Coverage": frozenset(
        "resourceType id meta beneficiary extension payor period status subscriber".split()
    ),
    "Invoice": frozenset(
        "resourceType id meta account date extension lineItem status subject".split()
    ),
    "Claim": frozenset(
        "resourceType id meta created extension insurer item patient provider status".split()
    ),
}

REQUIRED: dict[str, tuple[str, ...]] = {
    "Organization": tuple("name".split()),
    "RelatedPerson": tuple("patient name".split()),
    "Patient": tuple("name gender".split()),
    "Practitioner": tuple("name".split()),
    "Encounter": tuple("status class subject period".split()),
    "Condition": tuple("code subject encounter".split()),
    "Immunization": tuple("status vaccineCode patient occurrenceDateTime".split()),
    "Observation": tuple("status code subject effectiveDateTime".split()),
    "MedicationRequest": tuple("status medicationCodeableConcept subject encounter".split()),
    "MedicationDispense": tuple("status medicationCodeableConcept subject quantity".split()),
    "Coverage": tuple("status beneficiary payor".split()),
    "Invoice": tuple("status account".split()),
    "Claim": tuple("status patient".split()),
}

# Extension names (after EXTENSION_PREFIX) the profile defines.
EXTENSIONS = frozenset(
    "actor annual-limit-cents appointment approved-cents branch branch-status "
    "breed claimed-cents copay-percent coverage coverage-percent "
    "deductible-cents diagnosis-code discount-cents due-on eligible-cents "
    "encounter excess-cents incident-on is-main issued-by kind lab-order lot "
    "neutered outcome performed-at performed-by policy-number price-code "
    "procedure-code reason recorded-by role species tax-rate-bps timezone "
    "total-cents treatment-kind pawkeeper-status weight-grams witness".split()
)

_VALUE_KEYS = ("valueString", "valueBoolean", "valueInteger", "valueReference", "valueDate")


def full_url(resource_type: str, source_id: int) -> str:
    """Stable bundle identity for one source row, e.g. urn:pawkeeper:animal:3."""
    kind = {
        "Patient": "animal",
        "RelatedPerson": "owner",
        "Practitioner": "staff",
    }.get(resource_type, resource_type.lower())
    return f"urn:pawkeeper:{kind}:{source_id}"


def reference(resource_type: str, source_id: int) -> dict[str, str]:
    return {"reference": full_url(resource_type, source_id)}


def extension(name: str, value: Any) -> dict[str, Any]:
    """One profile extension; the value key follows the Python type."""
    if isinstance(value, bool):
        key = "valueBoolean"
    elif isinstance(value, int):
        key = "valueInteger"
    elif isinstance(value, dict):
        key = "valueReference"
    else:
        key = "valueString"
    return {"url": EXTENSION_PREFIX + name, key: value}


def extension_value(resource: dict[str, Any], name: str) -> Any:
    for item in resource.get("extension", []):
        if item.get("url") == EXTENSION_PREFIX + name:
            for key in _VALUE_KEYS:
                if key in item:
                    return item[key]
    return None


def _fail(message: str) -> None:
    raise ValidationError(f"invalid bundle: {message}")


def _check_extensions(resource: dict[str, Any], label: str) -> None:
    extensions = resource.get("extension", [])
    if not isinstance(extensions, list):
        _fail(f"{label} extension must be a list")
    for item in extensions:
        if not isinstance(item, dict) or set(item) - {"url", *_VALUE_KEYS}:
            _fail(f"{label} has a malformed extension {item!r}")
        url = item.get("url")
        if not isinstance(url, str) or not url.startswith(EXTENSION_PREFIX):
            _fail(f"{label} extension url {url!r} is not in the Pawkeeper profile")
        if url.removeprefix(EXTENSION_PREFIX) not in EXTENSIONS:
            _fail(f"{label} extension {url!r} is not defined by the profile")
        values = [key for key in _VALUE_KEYS if key in item]
        if len(values) != 1:
            _fail(f"{label} extension {url!r} must carry exactly one value")


def _references(value: Any) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        ref = value.get("reference")
        if isinstance(ref, str):
            found.append(ref)
        for item in value.values():
            found.extend(_references(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(_references(item))
    return found


def validate_bundle(bundle: Any) -> list[dict[str, Any]]:
    """Validate structure and references; return the entry resources.

    Raises ValidationError (exit 2) on anything unusable: the bundle
    is refused whole, never partially interpreted.
    """
    if not isinstance(bundle, dict):
        _fail("top level must be a JSON object")
    unknown = set(bundle) - {"resourceType", "id", "meta", "type", "total", "entry"}
    if unknown:
        _fail(f"unknown top-level field(s): {', '.join(sorted(unknown))}")
    if bundle.get("resourceType") != "Bundle":
        _fail("resourceType must be 'Bundle'")
    if bundle.get("type") != "collection":
        _fail("bundle type must be 'collection'")
    meta = bundle.get("meta")
    profiles = meta.get("profile") if isinstance(meta, dict) else None
    if profiles != [PROFILE_URL]:
        _fail(f"meta.profile must be [{PROFILE_URL!r}]")
    entries = bundle.get("entry")
    if not isinstance(entries, list) or not entries:
        _fail("entry must be a non-empty list")
    if bundle.get("total") != len(entries):
        _fail("total does not match the entry count")
    resources: list[dict[str, Any]] = []
    urls: set[str] = set()
    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict) or set(entry) != {"fullUrl", "resource"}:
            _fail(f"entry {index} must carry exactly fullUrl and resource")
        url, resource = entry["fullUrl"], entry["resource"]
        if not isinstance(url, str) or not url.startswith("urn:pawkeeper:"):
            _fail(f"entry {index} fullUrl {url!r} is not a urn:pawkeeper: identity")
        if url in urls:
            _fail(f"duplicate fullUrl {url!r}")
        urls.add(url)
        if not isinstance(resource, dict):
            _fail(f"entry {index} resource must be an object")
        resource_type = resource.get("resourceType")
        if resource_type not in FIELDS:
            _fail(f"entry {index} has unknown resourceType {resource_type!r}")
        label = f"{resource_type} {url}"
        extra = set(resource) - FIELDS[str(resource_type)]
        if extra:
            _fail(f"{label} has unknown field(s): {', '.join(sorted(extra))}")
        for field in REQUIRED[str(resource_type)]:
            if resource.get(field) in (None, "", []):
                _fail(f"{label} is missing required field {field!r}")
        if not isinstance(resource.get("id"), str) or not resource["id"]:
            _fail(f"{label} id must be a non-empty string")
        resource_meta = resource.get("meta")
        if not isinstance(resource_meta, dict) or resource_meta.get("profile") != [PROFILE_URL]:
            _fail(f"{label} meta.profile must name the Pawkeeper profile")
        _check_extensions(resource, label)
        resources.append(resource)
    patients = [r for r in resources if r["resourceType"] == "Patient"]
    if len(patients) != 1:
        _fail(f"an animal bundle carries exactly one Patient, found {len(patients)}")
    for entry, resource in zip(entries, resources, strict=True):
        for ref in _references(resource):
            if ref not in urls:
                _fail(f"{entry['fullUrl']} references {ref!r}, which is not in the bundle")
    return resources


def entry_url(bundle: dict[str, Any], resource: dict[str, Any]) -> str:
    """The fullUrl under which ``resource`` sits in ``bundle``."""
    for entry in bundle["entry"]:
        if entry["resource"] is resource:
            return str(entry["fullUrl"])
    raise AssertionError("resource not in bundle")  # pragma: no cover
