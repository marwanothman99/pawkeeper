"""Travel and export health certification: rules and drafts.

A destination rule (``certificate_requirements``) is what one
country demands - rabies cover and the wait after it, a tapeworm
treatment inside a window of hours before travel, a clinical
examination inside its own window - recorded by the operator,
never seeded, because entry rules are theirs to keep current.

A certificate starts as a draft for one living animal: the client
is derived from the animal, the microchip number is snapshotted
from the animal record, and the rabies vaccination relied on is
the named dose or the latest rabies dose given on or before the
travel date, its administered and due dates snapshotted beside
its id so the issued document says what was relied on even if
the record later grows a booster. Examination and tapeworm
stamps land on the draft (re-stamping corrects a draft); the
lifecycle in ``pawkeeper.travel_lifecycle`` judges readiness,
issues, uses and cancels. An issued certificate is immutable.
"""

from __future__ import annotations

from pawkeeper.branches import branch_filter_id, resolve_branch
from pawkeeper.common import (
    audit_now,
    fetch_filtered,
    insert_created,
    mutating,
    now_iso,
    result_getter,
)
from pawkeeper.errors import InvalidStateError, ValidationError
from pawkeeper.registry import (
    get_animal,
    require_active_staff,
    require_active_veterinarian,
    require_living_animal,
)
from pawkeeper.results_travel import TravelCertificate, travel_certificate_from_row
from pawkeeper.store import Store
from pawkeeper.travel_rules import clean_country
from pawkeeper.vaccinations import get_vaccination
from pawkeeper.validation import (
    optional_text,
    parse_date,
    past_instant_or_now,
    require_choice,
    require_optional_ids,
    require_positive_id,
)

STATUSES = ("draft", "issued", "used", "cancelled")
EFFECTIVE_STATUSES = (*STATUSES, "expired")

CERTIFICATE_SELECT = (
    "SELECT c.id, c.animal_id, a.name AS animal_name, c.owner_id,"
    " o.full_name AS owner_name, c.branch_id, b.code AS branch_code,"
    " c.destination_country, c.travel_on, c.status,"
    " c.certificate_number, c.microchip_number,"
    " c.rabies_vaccination_id, c.rabies_administered_on,"
    " c.rabies_due_on, c.clinical_exam_at, c.clinical_exam_by,"
    " examiner.full_name AS clinical_exam_by_name,"
    " c.tapeworm_treated_at, c.tapeworm_treated_by,"
    " treater.full_name AS tapeworm_treated_by_name,"
    " c.issuing_vet_id, issuer.full_name AS issuing_vet_name,"
    " c.issued_at, c.used_at, c.cancelled_at, c.cancel_reason,"
    " c.notes, c.created_by, c.created_at"
    " FROM travel_certificates c"
    " JOIN animals a ON a.id = c.animal_id"
    " JOIN owners o ON o.id = c.owner_id"
    " JOIN branches b ON b.id = c.branch_id"
    " LEFT JOIN staff examiner ON examiner.id = c.clinical_exam_by"
    " LEFT JOIN staff treater ON treater.id = c.tapeworm_treated_by"
    " LEFT JOIN staff issuer ON issuer.id = c.issuing_vet_id"
)

get_certificate = result_getter(
    CERTIFICATE_SELECT, "c", "travel certificate", travel_certificate_from_row
)


def _rabies_snapshot(
    store: Store, animal_id: int, travel_on: str, vaccination_id: int | None
) -> tuple[int | None, str | None, str | None]:
    """The rabies dose relied on: named, else latest by travel date.

    A named dose must be this animal's and a rabies vaccine; the
    derived dose is the latest rabies vaccination administered on
    or before travel, so a booster booked after the journey is
    never silently relied on for it.
    """
    if vaccination_id is not None:
        require_positive_id(vaccination_id, field="vaccination id")
        dose = get_vaccination(store, vaccination_id)
        if dose["animal_id"] != animal_id:
            raise ValidationError(f"vaccination {vaccination_id} is for a different animal")
        if "rabies" not in dose["vaccine"].lower():
            raise ValidationError(
                f"vaccination {vaccination_id} is {dose['vaccine']}, not a rabies vaccination"
            )
        return dose["id"], dose["administered_on"], dose["due_on"]
    row = store.connection.execute(
        "SELECT id, administered_on, due_on FROM vaccinations"
        " WHERE animal_id = ? AND lower(vaccine) LIKE '%rabies%'"
        " AND administered_on <= ?"
        " ORDER BY administered_on DESC, id DESC LIMIT 1",
        (animal_id, travel_on),
    ).fetchone()
    if row is None:
        return None, None, None
    return int(row[0]), str(row[1]), str(row[2])


def _draft_snapshot(
    store: Store,
    animal_id: int,
    microchip: str | None,
    country: str,
    travel: str,
    vaccination_id: int | None,
) -> tuple[str, str, str | None, int | None, str | None, str | None]:
    """Destination, travel date and the chip/rabies snapshots, as stored."""
    dose_id, given_on, due_on = _rabies_snapshot(store, animal_id, travel, vaccination_id)
    return country, travel, microchip, dose_id, given_on, due_on


@mutating
def create_certificate(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    destination_country: str,
    travel_on: str,
    branch: str | int | None = None,
    vaccination_id: int | None = None,
    notes: str | None = None,
) -> TravelCertificate:
    """Open a draft certificate; evidence stamps land on it later."""
    require_positive_id(animal_id, field="animal id")
    animal = get_animal(store, animal_id)
    require_living_animal(store, animal_id, what="travel certificate")
    country = clean_country(destination_country)
    travel = parse_date(travel_on, field="travel on").isoformat()
    site = resolve_branch(store, branch, require_active=True)
    snapshot = _draft_snapshot(
        store, animal_id, animal["microchip"], country, travel, vaccination_id
    )
    certificate_id = insert_created(
        store,
        "INSERT INTO travel_certificates (animal_id, owner_id, branch_id,"
        " destination_country, travel_on, status, microchip_number,"
        " rabies_vaccination_id, rabies_administered_on, rabies_due_on,"
        " notes, created_by, created_at)"
        " VALUES (?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?, ?, ?, ?)",
        (
            animal_id,
            animal["owner_id"],
            site["id"],
            *snapshot,
            optional_text(notes, field="notes"),
            actor,
            now_iso(),
        ),
        actor=actor,
        entity="travel_certificate",
        detail=f"{animal['name']} to {country} on {travel}",
    )
    return get_certificate(store, certificate_id)


def require_draft(certificate: TravelCertificate, *, what: str) -> None:
    """Only a draft can still gather evidence or be revised."""
    if certificate["status"] != "draft":
        raise InvalidStateError(
            f"travel certificate {certificate['id']} is {certificate['effective_status']}"
            f" and cannot {what}; issued certificates are immutable"
        )


@mutating
def update_certificate(
    store: Store,
    *,
    actor: str,
    certificate_id: int,
    destination_country: str | None = None,
    travel_on: str | None = None,
    vaccination_id: int | None = None,
    notes: str | None = None,
) -> TravelCertificate:
    """Revise a draft, refreshing its microchip and rabies snapshots.

    The refresh is the remedy readiness names when the animal
    record has gained a chip or a booster since the draft opened:
    the snapshot is re-taken from the record, never typed over.
    """
    certificate = get_certificate(store, certificate_id)
    require_draft(certificate, what="be revised")
    require_living_animal(store, certificate["animal_id"], what="travel certificate")
    animal = get_animal(store, certificate["animal_id"])
    country = (
        clean_country(destination_country)
        if destination_country is not None
        else certificate["destination_country"]
    )
    travel = (
        parse_date(travel_on, field="travel on").isoformat()
        if travel_on is not None
        else certificate["travel_on"]
    )
    snapshot = _draft_snapshot(
        store, certificate["animal_id"], animal["microchip"], country, travel, vaccination_id
    )
    store.connection.execute(
        "UPDATE travel_certificates SET destination_country = ?, travel_on = ?,"
        " microchip_number = ?, rabies_vaccination_id = ?,"
        " rabies_administered_on = ?, rabies_due_on = ?, notes = ? WHERE id = ?",
        (
            *snapshot,
            optional_text(notes, field="notes") if notes is not None else certificate["notes"],
            certificate_id,
        ),
    )
    audit_now(store, actor, "update", "travel_certificate", certificate_id, f"to {country}")
    return get_certificate(store, certificate_id)


def _stamp(
    store: Store,
    actor: str,
    certificate_id: int,
    *,
    staff_id: int,
    at: str | None,
    kind: str,
) -> TravelCertificate:
    certificate = get_certificate(store, certificate_id)
    require_draft(certificate, what=f"take a {kind} stamp")
    require_living_animal(store, certificate["animal_id"], what="travel certificate")
    if kind == "clinical exam":
        require_active_veterinarian(store, staff_id)
        columns = "clinical_exam_at = ?, clinical_exam_by = ?"
    else:
        require_active_staff(store, staff_id)
        columns = "tapeworm_treated_at = ?, tapeworm_treated_by = ?"
    stamp = past_instant_or_now(at, field=f"{kind} at")
    store.connection.execute(
        f"UPDATE travel_certificates SET {columns} WHERE id = ?",  # noqa: S608
        (stamp, staff_id, certificate_id),
    )
    audit_now(store, actor, kind.replace(" ", "_"), "travel_certificate", certificate_id, stamp)
    return get_certificate(store, certificate_id)


@mutating
def record_clinical_exam(
    store: Store, *, actor: str, certificate_id: int, veterinarian_id: int, at: str | None = None
) -> TravelCertificate:
    """Stamp the pre-travel clinical examination (a veterinarian)."""
    return _stamp(
        store, actor, certificate_id, staff_id=veterinarian_id, at=at, kind="clinical exam"
    )


@mutating
def record_tapeworm_treatment(
    store: Store, *, actor: str, certificate_id: int, staff_id: int, at: str | None = None
) -> TravelCertificate:
    """Stamp the tapeworm treatment given before travel."""
    return _stamp(store, actor, certificate_id, staff_id=staff_id, at=at, kind="tapeworm treatment")


def list_certificates(
    store: Store,
    *,
    destination_country: str | None = None,
    status: str | None = None,
    animal_id: int | None = None,
    owner_id: int | None = None,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[TravelCertificate]:
    """Certificates by travel date; ``expired`` is the derived status."""
    require_choice(status, EFFECTIVE_STATUSES, field="status")
    require_optional_ids(animal_id=animal_id, owner_id=owner_id)
    country = clean_country(destination_country) if destination_country else None
    stored = "issued" if status == "expired" else status
    return fetch_filtered(
        store,
        CERTIFICATE_SELECT,
        {
            "animal_id": ("c.animal_id = :animal_id", animal_id),
            "owner_id": ("c.owner_id = :owner_id", owner_id),
            "branch_id": ("c.branch_id = :branch_id", branch_filter_id(store, branch)),
            "status": ("c.status = :status", stored),
            "destination_country": ("c.destination_country = :destination_country", country),
        },
        order="c.travel_on, c.id",
        convert=travel_certificate_from_row,
        limit=limit,
        extra_where=("c.travel_on < date('now')",) if status == "expired" else (),
    )
