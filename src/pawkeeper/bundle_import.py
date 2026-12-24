"""Animal bundle import: profile resources into domain creators.

One transaction for the whole bundle with a savepoint per resource,
mirroring entity import: a bad resource is reported with its typed
error and skipped, good resources commit, and the result is partial
(exit 1) rather than dressed as success. Duplicates are detected by
the natural keys the domain already enforces - branch code, owner and
staff email, microchip, visit identity, vaccination identity, lab
analyte - and skipped with the existing row mapped, unless the
existing row disagrees on identity fields, which is a conflict
failure. Financial and audit-shaped resources (Coverage, Invoice,
Claim, MedicationDispense, surgery/appointment encounters, vitals)
are exported for the record and reported not-importable here:
recreating them row by row would forge approvals and stock history,
the same line entity import draws for rotas and controlled drugs.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pawkeeper.bundle_import_clinical import (
    import_condition,
    import_immunisation,
    import_medication_request,
    import_observation,
)
from pawkeeper.bundle_import_identity import (
    import_organisation,
    import_owner,
    import_patient,
    import_practitioner,
    ref,
)
from pawkeeper.bundle_profile import TYPE_ORDER, extension_value, validate_bundle
from pawkeeper.clinical import close_visit, open_visit
from pawkeeper.common import (
    audit_now,
)
from pawkeeper.errors import PawkeeperError, ValidationError
from pawkeeper.store import Store
from pawkeeper.validation import require_actor

_NOT_IMPORTABLE = {
    "Coverage": "insurance coverage is exported for the record, not recreated",
    "Invoice": "invoices are financial records, exported for the record, not recreated",
    "Claim": "claims carry insurer decisions, exported for the record, not recreated",
    "MedicationDispense": "dispensing is stock history, exported for the record, not recreated",
}


class _Importer:
    """State for one bundle import: url -> new id, plus lab orders."""

    def __init__(self, store: Store, actor: str) -> None:
        self.store = store
        self.actor = actor
        self.mapping: dict[str, int] = {}
        self.lab_orders: dict[tuple[str, str, int], int] = {}
        self.open_visits: list[tuple[str, dict[str, Any], int]] = []

    def mapped(self, url: str) -> int:
        if url not in self.mapping:
            raise ValidationError(f"depends on {url}, which was not imported")
        return self.mapping[url]

    def existing(self, sql: str, params: tuple[Any, ...]) -> dict[str, Any] | None:
        row = self.store.connection.execute(sql, params).fetchone()
        return dict(row) if row is not None else None

    # Each handler returns ("imported"|"skipped", new_id).
    def encounter(self, url: str, resource: dict[str, Any]) -> tuple[str, int]:
        kind = extension_value(resource, "kind")
        if kind != "visit":
            raise ValidationError(
                f"{kind or 'unknown'} encounters are exported for the record, not recreated"
            )
        animal_id = self.mapped(ref(resource["subject"]))
        participants = resource.get("participant") or []
        if not participants:
            raise ValidationError("visit Encounter must name its veterinarian participant")
        vet_id = self.mapped(ref(participants[0].get("individual")))
        period = resource["period"]
        started = str(period.get("start") or "")
        found = self.existing(
            "SELECT id FROM visits WHERE animal_id = ? AND veterinarian_id = ?"
            " AND started_at = ?",
            (animal_id, vet_id, started),
        )
        if found is not None:
            return "skipped", int(found["id"])
        reasons = resource.get("reasonCode") or []
        notes = resource.get("note") or []
        created = open_visit(
            self.store,
            actor=self.actor,
            animal_id=animal_id,
            veterinarian_id=vet_id,
            started_at=started,
            presenting_complaint=str(reasons[0].get("text") if reasons else ""),
            notes=str(notes[0].get("text")) if notes else None,
            weight_grams=extension_value(resource, "weight-grams"),
        )
        visit_id = int(created["id"])
        if extension_value(resource, "pawkeeper-status") == "closed":
            # Closed after conditions/treatments import into the open
            # visit, exactly as the record was built originally.
            self.open_visits.append((url, resource, visit_id))
        return "imported", visit_id

    def dispatch(self, url: str, resource: dict[str, Any]) -> tuple[str, int]:
        kind = str(resource["resourceType"])
        if kind in _NOT_IMPORTABLE:
            raise ValidationError(_NOT_IMPORTABLE[kind])
        handlers: dict[str, Callable[[], tuple[str, int]]] = {
            "Organization": lambda: import_organisation(self, resource),
            "RelatedPerson": lambda: import_owner(self, resource),
            "Patient": lambda: import_patient(self, resource),
            "Practitioner": lambda: import_practitioner(self, resource),
            "Encounter": lambda: self.encounter(url, resource),
            "Condition": lambda: import_condition(self, resource),
            "Immunization": lambda: import_immunisation(self, resource),
            "Observation": lambda: import_observation(self, resource),
            "MedicationRequest": lambda: import_medication_request(self, resource),
        }
        return handlers[kind]()


def import_bundle(store: Store, *, actor: str, bundle: Any) -> dict[str, Any]:
    """Import a validated bundle; see module docstring for the rules."""
    actor = require_actor(actor)
    resources = validate_bundle(bundle)
    entries = list(zip(bundle["entry"], resources, strict=True))
    order = {kind: index for index, kind in enumerate(TYPE_ORDER)}
    entries.sort(key=lambda pair: (order[pair[1]["resourceType"]], pair[0]["fullUrl"]))
    importer = _Importer(store, actor)
    counts = {"imported": 0, "skipped": 0}
    errors: list[dict[str, Any]] = []
    with store.transaction():
        for entry, resource in entries:
            url = str(entry["fullUrl"])
            store.connection.execute("SAVEPOINT bundle_resource")
            try:
                outcome, new_id = importer.dispatch(url, resource)
            except PawkeeperError as error:
                store.connection.execute("ROLLBACK TO bundle_resource")
                errors.append({"resource": url, "error": error.code, "message": error.message})
            else:
                counts[outcome] += 1
                importer.mapping[url] = new_id
            finally:
                store.connection.execute("RELEASE bundle_resource")
        for url, resource, visit_id in importer.open_visits:
            store.connection.execute("SAVEPOINT bundle_close")
            try:
                period = resource["period"]
                close_visit(
                    store,
                    actor=actor,
                    visit_id=visit_id,
                    ended_at=str(period.get("end") or period.get("start")),
                )
            except PawkeeperError as error:
                store.connection.execute("ROLLBACK TO bundle_close")
                errors.append({"resource": url, "error": error.code, "message": error.message})
            finally:
                store.connection.execute("RELEASE bundle_close")
        audit_now(
            store,
            actor,
            "import",
            "bundle",
            0,
            f"{counts['imported']} imported, {counts['skipped']} skipped," f" {len(errors)} failed",
        )
    return {
        "imported": counts["imported"],
        "skipped": counts["skipped"],
        "failed": len(errors),
        "errors": errors,
        "mapping": importer.mapping,
    }
