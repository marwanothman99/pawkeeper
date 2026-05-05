"""Dispensing against a prescription, and the label each fill prints.

A fill draws stock through the shared FEFO core in ``vetora.stock``
- the same expired-batch refusal, all-or-nothing usable check,
controlled-drug witness and closed-period guard as manual dispensing
- inside the same transaction as the dispensing event and its batch
snapshot lines, so the stock decrement and the pharmacy record commit
together or not at all. A fill may not exceed the quantity prescribed
for one fill, nor the authorised total remaining; dispensing the last
of the authorised total completes the prescription in the same
transaction. An expired or cancelled prescription, and a deceased
animal, refuse the fill.

The label is deterministic text generated from the prescription and
the event's batch snapshot - animal, owner, medicine, dose, warnings,
lots and expiries - so reprinting an old fill's label says what the
original said, including the repeats that remained after that fill.
"""

from __future__ import annotations

import json

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import audit_now, fetch_filtered, fetch_result, insert_row, mutation, now_iso
from vetora.errors import InvalidStateError, ValidationError
from vetora.inventory import get_medicine, require_witness
from vetora.pharmacy import get_prescription
from vetora.pharmacy_labels import label_text, repeats_after
from vetora.pharmacy_refills import require_approved_refill
from vetora.registry import require_active_staff, require_living_animal
from vetora.results_pharmacy import (
    DispensingBatchLine,
    DispensingEvent,
    DispensingResult,
    PharmacyLabel,
    Prescription,
    batch_line_from_row,
    dispensing_event_from_row,
)
from vetora.stock import dispense_fefo
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_date,
    past_instant_or_now,
    require_bounded_int,
    require_positive_id,
)

DISPENSER_ROLES = ("veterinarian", "nurse")

EVENT_SELECT = (
    "SELECT e.id, e.prescription_id, p.animal_id, a.name AS animal_name,"
    " p.branch_id, br.code AS branch_code, m.sku, m.name AS medicine_name,"
    " m.unit, m.controlled, e.dispensed_by, s.full_name AS dispensed_by_name,"
    " e.dispensed_at, e.quantity, e.label_printed, e.witness, e.notes,"
    " e.created_by, e.created_at FROM dispensing_events e"
    " JOIN prescriptions p ON p.id = e.prescription_id"
    " JOIN animals a ON a.id = p.animal_id"
    " JOIN branches br ON br.id = p.branch_id"
    " JOIN medicines m ON m.id = p.medicine_id"
    " JOIN staff s ON s.id = e.dispensed_by"
)
_LINE_SELECT = (
    "SELECT id, event_id, batch_id, movement_id, lot, expires_on, quantity"
    " FROM dispensing_event_batches"
)


def _attach_batches(store: Store, events: list[DispensingEvent]) -> list[DispensingEvent]:
    """Batch snapshot lines for a page of events, in one bound query."""
    if not events:
        return events
    ids = json.dumps([event["id"] for event in events])
    lines: dict[int, list[DispensingBatchLine]] = {event["id"]: [] for event in events}
    for row in store.connection.execute(
        # _LINE_SELECT is a closed literal; the ids bind through json_each.
        _LINE_SELECT + " WHERE event_id IN (SELECT value FROM json_each(?)) ORDER BY id",  # noqa: S608
        (ids,),
    ).fetchall():
        line = batch_line_from_row(row)
        lines[line["event_id"]].append(line)
    for event in events:
        event["batches"] = lines[event["id"]]
    return events


def get_dispensing_event(store: Store, event_id: int) -> DispensingEvent:
    require_positive_id(event_id, field="dispensing event id")
    event = fetch_result(
        store,
        EVENT_SELECT + " WHERE e.id = ?",
        (event_id,),
        missing=f"dispensing event {event_id} does not exist",
        convert=dispensing_event_from_row,
    )
    return _attach_batches(store, [event])[0]


def list_dispensing_events(
    store: Store,
    *,
    prescription_id: int | None = None,
    animal_id: int | None = None,
    branch: str | int | None = None,
    sku: str | None = None,
    limit: int = 200,
) -> list[DispensingEvent]:
    if prescription_id is not None:
        get_prescription(store, prescription_id)
    if animal_id is not None:
        require_positive_id(animal_id, field="animal id")
    clean_sku = get_medicine(store, sku)["sku"] if sku else None
    events = fetch_filtered(
        store,
        EVENT_SELECT,
        {
            "prescription_id": ("e.prescription_id = :prescription_id", prescription_id),
            "animal_id": ("p.animal_id = :animal_id", animal_id),
            "branch_id": ("p.branch_id = :branch_id", branch_filter_id(store, branch)),
            "sku": ("m.sku = :sku", clean_sku),
        },
        order="e.dispensed_at DESC, e.id DESC",
        convert=dispensing_event_from_row,
        limit=limit,
    )
    return _attach_batches(store, events)


def dispensing_label(store: Store, event_id: int) -> PharmacyLabel:
    """Regenerate one fill's label from its snapshot, byte for byte."""
    event = get_dispensing_event(store, event_id)
    prescription = get_prescription(store, event["prescription_id"])
    return {
        "dispensing_event_id": event["id"],
        "prescription_id": prescription["id"],
        "label_printed": event["label_printed"],
        "label": label_text(prescription, event, repeats_after(store, prescription, event_id)),
    }


def _require_dispenser(store: Store, staff_id: int) -> None:
    member = require_active_staff(store, staff_id)
    if member["role"] not in DISPENSER_ROLES:
        raise ValidationError(
            f"staff member {staff_id} is a {member['role']};"
            " dispensing is veterinarian or nurse work"
        )


def _require_fillable(
    store: Store, prescription: Prescription, *, quantity: int, stamp: str
) -> None:
    """The prescription-side guards every fill must pass."""
    if prescription["status"] != "active":
        raise InvalidStateError(
            f"prescription {prescription['id']} is {prescription['status']}"
            " and cannot be dispensed against"
        )
    if stamp < prescription["issued_at"]:
        raise ValidationError("dispensed at must not be before the prescription was issued")
    if stamp[:10] > prescription["expires_on"]:
        raise InvalidStateError(
            f"prescription {prescription['id']} expired on"
            f" {prescription['expires_on']}; it cannot be dispensed against"
        )
    require_living_animal(store, prescription["animal_id"], what="dispensing")
    if quantity > prescription["quantity_prescribed"]:
        raise ValidationError(
            f"a fill may not exceed the {prescription['quantity_prescribed']}"
            f" {prescription['unit']} prescribed; cannot dispense {quantity}"
        )
    if quantity > prescription["quantity_remaining"]:
        raise InvalidStateError(
            f"only {prescription['quantity_remaining']} {prescription['unit']}"
            f" remain authorised on prescription {prescription['id']}"
            f" ({prescription['quantity_dispensed']} of"
            f" {prescription['total_authorised']} dispensed);"
            f" cannot dispense {quantity}"
        )


def dispense_prescription(
    store: Store,
    *,
    actor: str,
    prescription_id: int,
    dispensed_by: int,
    quantity: int | None = None,
    dispensed_at: str | None = None,
    witness: str | None = None,
    label_printed: bool = True,
    refill_request_id: int | None = None,
    notes: str | None = None,
) -> DispensingResult:
    with mutation(store, actor) as actor:
        if not isinstance(label_printed, bool):
            raise ValidationError("label printed must be true or false")
        fill = (
            require_bounded_int(quantity, field="quantity", minimum=1, maximum=100000)
            if quantity is not None
            else None
        )
        stamp = past_instant_or_now(dispensed_at, field="dispensed at")
        clean_notes = optional_text(notes, field="notes", max_length=500)
        prescription = get_prescription(store, prescription_id)
        _require_dispenser(store, dispensed_by)
        amount = fill if fill is not None else prescription["quantity_prescribed"]
        _require_fillable(store, prescription, quantity=amount, stamp=stamp)
        site = resolve_branch(store, prescription["branch_id"], require_active=True)
        medicine = get_medicine(store, prescription["sku"])
        clean_witness = require_witness(medicine, actor, witness)
        if refill_request_id is not None:
            require_approved_refill(store, refill_request_id, prescription_id)
        movements = dispense_fefo(
            store,
            medicine=medicine,
            site=site,
            quantity=amount,
            today=parse_date(stamp[:10], field="dispensed at"),
            actor=actor,
            witness=clean_witness,
            animal_id=prescription["animal_id"],
            reason=f"prescription {prescription_id}",
        )
        event_id = insert_row(
            store,
            "INSERT INTO dispensing_events (prescription_id, dispensed_by,"
            " dispensed_at, quantity, label_printed, witness, notes,"
            " created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                prescription_id,
                dispensed_by,
                stamp,
                amount,
                1 if label_printed else 0,
                clean_witness,
                clean_notes,
                actor,
                now_iso(),
            ),
        )
        for movement in movements:
            insert_row(
                store,
                "INSERT INTO dispensing_event_batches (event_id, batch_id,"
                " movement_id, lot, expires_on, quantity)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    event_id,
                    movement["batch_id"],
                    movement["movement_id"],
                    movement["lot"],
                    movement["expires_on"],
                    -movement["quantity_delta"],
                ),
            )
        if refill_request_id is not None:
            store.connection.execute(
                "UPDATE refill_requests SET dispensing_event_id = ? WHERE id = ?",
                (event_id, refill_request_id),
            )
        if amount == prescription["quantity_remaining"]:
            store.connection.execute(
                "UPDATE prescriptions SET status = 'completed', status_at = ?,"
                " status_reason = 'authorised quantity dispensed' WHERE id = ?",
                (stamp, prescription_id),
            )
        audit_now(
            store,
            actor,
            "dispense",
            "prescription",
            prescription_id,
            f"{site['code']} {medicine['sku']} x{amount} event {event_id}",
        )
    event = get_dispensing_event(store, event_id)
    updated = get_prescription(store, prescription_id)
    return {
        "prescription": updated,
        "event": event,
        "label": label_text(updated, event, updated["repeats_remaining"]),
    }
