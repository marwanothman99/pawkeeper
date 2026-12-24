"""Travel-certificate readiness and lifecycle: issue, use, cancel.

Readiness judges a draft against its destination rule and names
every unmet requirement - no rule recorded, a deceased animal, a
missing or mismatched microchip snapshot, rabies cover that is
absent, too recent for the destination's wait or expired by the
travel date, a clinical examination outside its window, a
tapeworm treatment outside its window where one is required, or
a travel date already past. Windows are measured back from the
start of the travel day (UTC): a stamp inside the window and not
after that instant counts. Issuing re-runs readiness at the
issue date and refuses with the unmet codes, so the readiness
report and the issue guard can never disagree. Issued
certificates are immutable: they are used for the journey or
cancelled with a reason, nothing else.
"""

from __future__ import annotations

from datetime import timedelta

from pawkeeper.common import audit_now, mutating
from pawkeeper.common_guards import audit_status, require_transition
from pawkeeper.errors import ConflictError, InvalidStateError, ValidationError
from pawkeeper.registry import get_animal, require_active_veterinarian
from pawkeeper.results_travel import (
    CertificateReadiness,
    ReadinessCheck,
    TravelCertificate,
    TravelRule,
)
from pawkeeper.store import Store
from pawkeeper.travel import get_certificate
from pawkeeper.travel_rules import rule_for_country
from pawkeeper.validation import (
    parse_as_of,
    parse_date,
    parse_instant,
    past_instant_or_now,
    require_text,
    utc_midnight,
)

TRANSITIONS: dict[str, tuple[str, ...]] = {
    "draft": ("issued", "cancelled"),
    "issued": ("used", "cancelled"),
    "used": (),
    "cancelled": (),
}


def _window_check(
    code: str, stamp: str | None, travel_on: str, window_hours: int, label: str
) -> ReadinessCheck:
    if stamp is None:
        return {"code": code, "met": False, "detail": f"no {label} recorded"}
    deadline = utc_midnight(travel_on, field="travel on")
    moment = parse_instant(stamp, field=label)
    earliest = deadline - timedelta(hours=window_hours)
    if moment > deadline:
        detail = f"{label} {stamp} is after the travel date {travel_on}"
    elif moment < earliest:
        detail = f"{label} {stamp} is more than {window_hours} hours before travel on {travel_on}"
    else:
        return {"code": code, "met": True, "detail": f"{label} {stamp} inside its window"}
    return {"code": code, "met": False, "detail": detail}


def certificate_readiness(
    store: Store, *, certificate_id: int, as_of: str | None = None
) -> CertificateReadiness:
    """Every destination requirement for a draft, met or named unmet."""
    certificate = get_certificate(store, certificate_id)
    judged = parse_as_of(as_of)
    travel = parse_date(certificate["travel_on"], field="travel on")
    rule = rule_for_country(store, certificate["destination_country"])
    animal = get_animal(store, certificate["animal_id"])
    checks: list[ReadinessCheck] = [
        {
            "code": "draft",
            "met": certificate["status"] == "draft",
            "detail": f"certificate is {certificate['effective_status']}",
        },
        {
            "code": "destination_rule",
            "met": rule is not None,
            "detail": (
                f"rule recorded for {certificate['destination_country']}"
                if rule is not None
                else f"no destination rule recorded for {certificate['destination_country']}"
            ),
        },
        {
            "code": "animal_living",
            "met": not animal["deceased"],
            "detail": "animal is deceased" if animal["deceased"] else "animal is living",
        },
        {
            "code": "travel_date",
            "met": travel >= judged,
            "detail": f"travel on {certificate['travel_on']}, judged at {judged.isoformat()}",
        },
    ]
    chip = certificate["microchip_number"]
    if animal["microchip"] is None:
        chip_detail = "animal record has no microchip"
    elif chip is None:
        chip_detail = "draft has no microchip snapshot; update the draft to take one"
    elif chip != animal["microchip"]:
        chip_detail = (
            f"microchip snapshot {chip} does not match the animal record"
            f" {animal['microchip']}; update the draft to re-snapshot"
        )
    else:
        chip_detail = f"microchip {chip} matches the animal record"
    checks.append(
        {
            "code": "microchip",
            "met": chip is not None and chip == animal["microchip"],
            "detail": chip_detail,
        }
    )
    if rule is not None:
        checks.extend(_rule_checks(certificate, rule))
    unmet = [check["code"] for check in checks if not check["met"]]
    return {
        "certificate_id": certificate["id"],
        "destination_country": certificate["destination_country"],
        "travel_on": certificate["travel_on"],
        "as_of": judged.isoformat(),
        "ready": not unmet,
        "unmet": unmet,
        "checks": checks,
    }


def _rule_checks(certificate: TravelCertificate, rule: TravelRule) -> list[ReadinessCheck]:
    travel = parse_date(certificate["travel_on"], field="travel on")
    checks: list[ReadinessCheck] = []
    if rule["rabies_required"]:
        given = certificate["rabies_administered_on"]
        due = certificate["rabies_due_on"]
        wait = rule["rabies_min_days"]
        if given is None or due is None:
            detail = "no rabies vaccination recorded for this animal"
            met = False
        elif parse_date(given, field="rabies administered on") + timedelta(days=wait) > travel:
            detail = (
                f"rabies dose {given} is inside the {wait}-day wait"
                f" before travel on {certificate['travel_on']}"
            )
            met = False
        elif parse_date(due, field="rabies due on") < travel:
            detail = f"rabies cover expired {due}, before travel on {certificate['travel_on']}"
            met = False
        else:
            detail = f"rabies dose {given} valid to {due} for travel {certificate['travel_on']}"
            met = True
        checks.append({"code": "rabies", "met": met, "detail": detail})
    checks.append(
        _window_check(
            "clinical_exam",
            certificate["clinical_exam_at"],
            certificate["travel_on"],
            rule["exam_window_hours"],
            "clinical exam",
        )
    )
    if rule["tapeworm_required"]:
        checks.append(
            _window_check(
                "tapeworm",
                certificate["tapeworm_treated_at"],
                certificate["travel_on"],
                rule["tapeworm_window_hours"] or 0,
                "tapeworm treatment",
            )
        )
    return checks


def _stamp_after_issue(certificate: TravelCertificate, at: str | None, *, label: str) -> str:
    """A use/cancel stamp that cannot predate the issuing act."""
    stamp = past_instant_or_now(at, field=label)
    if certificate["issued_at"] is not None and stamp < certificate["issued_at"]:
        raise ValidationError(f"{label} must not be before the certificate was issued")
    return stamp


@mutating
def issue_certificate(
    store: Store,
    *,
    actor: str,
    certificate_id: int,
    veterinarian_id: int,
    certificate_number: str,
    at: str | None = None,
) -> TravelCertificate:
    """Issue a ready draft under a unique number, by a veterinarian."""
    certificate = get_certificate(store, certificate_id)
    require_transition(
        TRANSITIONS, f"travel certificate {certificate_id}", certificate["status"], "issued"
    )
    require_active_veterinarian(store, veterinarian_id)
    number = require_text(certificate_number, field="certificate number", max_length=64)
    issued = past_instant_or_now(at, field="issued at")
    issued_day = parse_instant(issued, field="issued at").date()
    readiness = certificate_readiness(
        store, certificate_id=certificate_id, as_of=issued_day.isoformat()
    )
    if not readiness["ready"]:
        raise InvalidStateError(
            f"travel certificate {certificate_id} is not ready to issue;"
            f" unmet: {', '.join(readiness['unmet'])}"
        )
    clash = store.connection.execute(
        "SELECT id FROM travel_certificates WHERE certificate_number = ?", (number,)
    ).fetchone()
    if clash is not None:
        raise ConflictError(f"certificate number {number} is already used")
    store.connection.execute(
        "UPDATE travel_certificates SET status = 'issued', certificate_number = ?,"
        " issuing_vet_id = ?, issued_at = ? WHERE id = ?",
        (number, veterinarian_id, issued, certificate_id),
    )
    audit_status(store, actor, "travel_certificate", certificate_id, "draft", "issued")
    audit_now(store, actor, "issue", "travel_certificate", certificate_id, number)
    return get_certificate(store, certificate_id)


@mutating
def use_certificate(
    store: Store, *, actor: str, certificate_id: int, at: str | None = None
) -> TravelCertificate:
    """Mark an issued certificate used for its journey."""
    certificate = get_certificate(store, certificate_id)
    require_transition(
        TRANSITIONS, f"travel certificate {certificate_id}", certificate["status"], "used"
    )
    used = _stamp_after_issue(certificate, at, label="used at")
    if parse_instant(used, field="used at").date() > parse_date(
        certificate["travel_on"], field="travel on"
    ):
        raise InvalidStateError(
            f"travel certificate {certificate_id} expired unused on"
            f" {certificate['travel_on']} and cannot be marked used after it"
        )
    store.connection.execute(
        "UPDATE travel_certificates SET status = 'used', used_at = ? WHERE id = ?",
        (used, certificate_id),
    )
    audit_status(store, actor, "travel_certificate", certificate_id, "issued", "used")
    return get_certificate(store, certificate_id)


@mutating
def cancel_certificate(
    store: Store,
    *,
    actor: str,
    certificate_id: int,
    reason: str,
    at: str | None = None,
) -> TravelCertificate:
    """Cancel a draft or issued certificate, with the reason kept."""
    certificate = get_certificate(store, certificate_id)
    require_transition(
        TRANSITIONS, f"travel certificate {certificate_id}", certificate["status"], "cancelled"
    )
    clean_reason = require_text(reason, field="cancel reason", max_length=500)
    cancelled = _stamp_after_issue(certificate, at, label="cancelled at")
    store.connection.execute(
        "UPDATE travel_certificates SET status = 'cancelled', cancelled_at = ?,"
        " cancel_reason = ? WHERE id = ?",
        (cancelled, clean_reason, certificate_id),
    )
    audit_status(
        store, actor, "travel_certificate", certificate_id, certificate["status"], "cancelled"
    )
    audit_now(store, actor, "cancel", "travel_certificate", certificate_id, clean_reason)
    return get_certificate(store, certificate_id)
