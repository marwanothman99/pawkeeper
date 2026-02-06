"""Prescriptions: authorisation to dispense one medicine to one animal.

A prescription names the animal, the prescribing veterinarian, the
branch whose stock fills it and the catalogued medicine, with the dose
instruction, the quantity per fill and the repeats authorised. The
total that may ever be dispensed against it is
``quantity_prescribed * (repeats_authorised + 1)``; what has been
dispensed, what remains and the repeats that leaves are derived from
the dispensing events in the SELECT, never stored, so they cannot
disagree with the fills. ``expired`` is likewise derived from
``expires_on``: the stored status is ``active``, ``completed`` (the
authorised total is dispensed) or ``cancelled``.

An optional chronic medication schedule link ties the prescription to
the adherence record for the same drug; the schedule must belong to
the same animal and, when it names a medicine, the same medicine.
Dispensing lives in ``vetora.pharmacy_dispensing``, refill requests
in ``vetora.pharmacy_refills`` and reporting in
``vetora.pharmacy_reporting``.
"""

from __future__ import annotations

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import (
    audit_now,
    audit_status,
    fetch_filtered,
    insert_row,
    now_iso,
    require_transition,
    result_getter,
)
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.inventory import get_medicine
from vetora.registry import get_animal, require_active_veterinarian, require_living_animal
from vetora.results_pharmacy import (
    Prescription,
    prescription_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_date,
    past_instant_or_now,
    require_actor,
    require_bounded_int,
    require_choice,
    require_positive_id,
    require_text,
)

PRESCRIPTION_STATUSES = ("active", "completed", "cancelled")
EFFECTIVE_STATUSES = ("active", "completed", "cancelled", "expired")
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "active": ("completed", "cancelled"),
    "completed": (),
    "cancelled": (),
}

# The derived dispensing totals live once; get, list and the
# refill-due report (which wraps this SELECT) differ only in
# filtering, so remaining quantity means the same everywhere.
PRESCRIPTION_SELECT = (
    "SELECT p.id, p.animal_id, a.name AS animal_name, a.species,"
    " a.owner_id, o.full_name AS owner_name,"
    " p.branch_id, br.code AS branch_code,"
    " p.medicine_id, m.sku, m.name AS medicine_name, m.unit, m.controlled,"
    " p.prescriber_id, s.full_name AS prescriber_name, p.schedule_id,"
    " p.dose_instructions, p.quantity_per_day, p.quantity_prescribed,"
    " p.repeats_authorised,"
    " p.quantity_prescribed * (p.repeats_authorised + 1) AS total_authorised,"
    " COALESCE(d.quantity_dispensed, 0) AS quantity_dispensed,"
    " p.quantity_prescribed * (p.repeats_authorised + 1)"
    "   - COALESCE(d.quantity_dispensed, 0) AS quantity_remaining,"
    " CASE WHEN p.quantity_prescribed * (p.repeats_authorised + 1)"
    "        - COALESCE(d.quantity_dispensed, 0) <= 0 THEN 0"
    "      ELSE (p.quantity_prescribed * (p.repeats_authorised + 1)"
    "        - COALESCE(d.quantity_dispensed, 0) - 1)"
    "        / p.quantity_prescribed END AS repeats_remaining,"
    " COALESCE(d.events, 0) AS dispensing_events, d.last_dispensed_at,"
    " p.issued_at, p.expires_on, p.status,"
    " CASE WHEN p.status = 'active' AND p.expires_on < date('now')"
    "      THEN 'expired' ELSE p.status END AS effective_status,"
    " p.status_at, p.status_reason, p.warnings, p.notes,"
    " p.created_by, p.created_at"
    " FROM prescriptions p"
    " JOIN animals a ON a.id = p.animal_id"
    " JOIN owners o ON o.id = a.owner_id"
    " JOIN branches br ON br.id = p.branch_id"
    " JOIN medicines m ON m.id = p.medicine_id"
    " JOIN staff s ON s.id = p.prescriber_id"
    " LEFT JOIN (SELECT prescription_id, SUM(quantity) AS quantity_dispensed,"
    "   COUNT(*) AS events, MAX(dispensed_at) AS last_dispensed_at"
    "   FROM dispensing_events GROUP BY prescription_id) d"
    "   ON d.prescription_id = p.id"
)

get_prescription = result_getter(PRESCRIPTION_SELECT, "p", "prescription", prescription_from_row)


def _require_schedule_link(
    store: Store, *, schedule_id: int, animal_id: int, medicine_id: int
) -> None:
    """A linked chronic schedule must be this animal's, for this drug."""
    require_positive_id(schedule_id, field="schedule id")
    row = store.connection.execute(
        "SELECT c.animal_id, m.medicine_id, m.drug_name, m.status"
        " FROM medication_schedules m"
        " JOIN chronic_conditions c ON c.id = m.condition_id WHERE m.id = ?",
        (schedule_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"medication schedule {schedule_id} does not exist")
    if int(row["animal_id"]) != animal_id:
        raise ValidationError(f"medication schedule {schedule_id} is for a different animal")
    if row["medicine_id"] is not None and int(row["medicine_id"]) != medicine_id:
        raise ValidationError(
            f"medication schedule {schedule_id} is for {row['drug_name']},"
            " a different medicine than the prescription"
        )
    if row["status"] == "stopped":
        raise InvalidStateError(
            f"medication schedule {schedule_id} is stopped; a prescription"
            " cannot be linked to a stopped schedule"
        )


def create_prescription(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    prescriber_id: int,
    sku: str,
    dose_instructions: str,
    quantity_prescribed: int,
    repeats_authorised: int = 0,
    quantity_per_day: int | None = None,
    issued_at: str | None = None,
    expires_on: str,
    branch: str | int | None = None,
    schedule_id: int | None = None,
    warnings: str | None = None,
    notes: str | None = None,
) -> Prescription:
    actor = require_actor(actor)
    dose = require_text(dose_instructions, field="dose instructions", max_length=500)
    quantity = require_bounded_int(
        quantity_prescribed, field="quantity prescribed", minimum=1, maximum=100000
    )
    repeats = require_bounded_int(
        repeats_authorised, field="repeats authorised", minimum=0, maximum=12
    )
    per_day = (
        require_bounded_int(quantity_per_day, field="quantity per day", minimum=1, maximum=1000)
        if quantity_per_day is not None
        else None
    )
    issued = past_instant_or_now(issued_at, field="issued at")
    expires = parse_date(expires_on, field="expires on")
    if expires.isoformat() < issued[:10]:
        raise ValidationError("expires on must not be before the prescription is issued")
    clean_warnings = optional_text(warnings, field="warnings", max_length=500)
    clean_notes = optional_text(notes, field="notes", max_length=500)
    with store.transaction():
        get_animal(store, animal_id)
        require_living_animal(store, animal_id, what="prescription")
        prescriber = require_active_veterinarian(store, prescriber_id)
        medicine = get_medicine(store, sku)
        site = resolve_branch(
            store, branch if branch is not None else prescriber["branch_id"], require_active=True
        )
        if schedule_id is not None:
            _require_schedule_link(
                store, schedule_id=schedule_id, animal_id=animal_id, medicine_id=medicine["id"]
            )
        prescription_id = insert_row(
            store,
            "INSERT INTO prescriptions (animal_id, branch_id, medicine_id,"
            " prescriber_id, schedule_id, dose_instructions, quantity_per_day,"
            " quantity_prescribed, repeats_authorised, issued_at, expires_on,"
            " status, warnings, notes, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)",
            (
                animal_id,
                site["id"],
                medicine["id"],
                prescriber_id,
                schedule_id,
                dose,
                per_day,
                quantity,
                repeats,
                issued,
                expires.isoformat(),
                clean_warnings,
                clean_notes,
                actor,
                now_iso(),
            ),
        )
        audit_now(
            store,
            actor,
            "create",
            "prescription",
            prescription_id,
            f"{site['code']} {medicine['sku']} x{quantity} repeats {repeats}",
        )
    return get_prescription(store, prescription_id)


def list_prescriptions(
    store: Store,
    *,
    animal_id: int | None = None,
    branch: str | int | None = None,
    sku: str | None = None,
    prescriber_id: int | None = None,
    status: str | None = None,
    limit: int = 200,
) -> list[Prescription]:
    if animal_id is not None:
        get_animal(store, animal_id)
    if prescriber_id is not None:
        require_positive_id(prescriber_id, field="prescriber id")
    require_choice(status, EFFECTIVE_STATUSES, field="status", include_value=False)
    clean_sku = get_medicine(store, sku)["sku"] if sku else None
    return fetch_filtered(
        store,
        PRESCRIPTION_SELECT,
        {
            "animal_id": ("p.animal_id = :animal_id", animal_id),
            "branch_id": ("p.branch_id = :branch_id", branch_filter_id(store, branch)),
            "sku": ("m.sku = :sku", clean_sku),
            "prescriber_id": ("p.prescriber_id = :prescriber_id", prescriber_id),
            "status": (
                "(CASE WHEN p.status = 'active' AND p.expires_on < date('now')"
                " THEN 'expired' ELSE p.status END) = :status",
                status,
            ),
        },
        order="p.issued_at DESC, p.id DESC",
        convert=prescription_from_row,
        limit=limit,
    )


def cancel_prescription(
    store: Store,
    *,
    actor: str,
    prescription_id: int,
    reason: str,
    cancelled_at: str | None = None,
) -> Prescription:
    actor = require_actor(actor)
    clean_reason = require_text(reason, field="reason", max_length=300)
    stamp = past_instant_or_now(cancelled_at, field="cancelled at")
    with store.transaction():
        prescription = get_prescription(store, prescription_id)
        require_transition(
            TRANSITIONS,
            f"prescription {prescription_id}",
            prescription["status"],
            "cancelled",
        )
        if stamp < prescription["issued_at"]:
            raise ValidationError("cancelled at must not be before the prescription was issued")
        store.connection.execute(
            "UPDATE prescriptions SET status = 'cancelled', status_at = ?,"
            " status_reason = ? WHERE id = ?",
            (stamp, clean_reason, prescription_id),
        )
        audit_status(store, actor, "prescription", prescription_id, "active", "cancelled")
    return get_prescription(store, prescription_id)
