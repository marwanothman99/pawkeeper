"""Refill requests: a client's ask for the next fill, decided by a vet.

A request names who asked and over which channel; at most one is
pending per prescription, so the queue never holds two asks for the
same next fill. Approval does not itself dispense - the fill still
goes through ``pharmacy_dispensing.dispense_prescription``, which may
link the approved request it fulfils - and a refusal must say why.
Only an active, unexpired prescription with authorised quantity
remaining can be asked about: a completed, cancelled or expired
prescription needs a new prescription, not a refill.
"""

from __future__ import annotations

from vetora.common import (
    audit_now,
    audit_status,
    fetch_filtered,
    insert_or_conflict,
    now_iso,
    require_transition,
    result_getter,
)
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.pharmacy import get_prescription
from vetora.registry import require_active_veterinarian
from vetora.results_pharmacy import RefillRequest, refill_request_from_row
from vetora.store import Store
from vetora.validation import (
    optional_text,
    past_instant_or_now,
    require_actor,
    require_bounded_int,
    require_choice,
    require_positive_id,
    require_text,
)

REFILL_CHANNELS = ("phone", "in_person", "email", "portal")
REFILL_STATUSES = ("pending", "approved", "refused")
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "pending": ("approved", "refused"),
    "approved": (),
    "refused": (),
}

REFILL_SELECT = (
    "SELECT r.id, r.prescription_id, p.animal_id, a.name AS animal_name,"
    " m.sku, r.requested_by, r.channel, r.requested_at,"
    " r.quantity_requested, r.status, r.decided_by,"
    " s.full_name AS decided_by_name, r.decided_at, r.decision_reason,"
    " r.dispensing_event_id, r.notes, r.created_by, r.created_at"
    " FROM refill_requests r"
    " JOIN prescriptions p ON p.id = r.prescription_id"
    " JOIN animals a ON a.id = p.animal_id"
    " JOIN medicines m ON m.id = p.medicine_id"
    " LEFT JOIN staff s ON s.id = r.decided_by"
)

get_refill_request = result_getter(REFILL_SELECT, "r", "refill request", refill_request_from_row)


def request_refill(
    store: Store,
    *,
    actor: str,
    prescription_id: int,
    requested_by: str,
    channel: str,
    requested_at: str | None = None,
    quantity_requested: int | None = None,
    notes: str | None = None,
) -> RefillRequest:
    actor = require_actor(actor)
    requester = require_text(requested_by, field="requested by", max_length=120)
    require_choice(channel, REFILL_CHANNELS, field="channel")
    stamp = past_instant_or_now(requested_at, field="requested at")
    quantity = (
        require_bounded_int(
            quantity_requested, field="quantity requested", minimum=1, maximum=100000
        )
        if quantity_requested is not None
        else None
    )
    clean_notes = optional_text(notes, field="notes", max_length=500)
    with store.transaction():
        prescription = get_prescription(store, prescription_id)
        if prescription["status"] != "active":
            raise InvalidStateError(
                f"prescription {prescription_id} is {prescription['status']};"
                " a refill cannot be requested against it"
            )
        if stamp[:10] > prescription["expires_on"]:
            raise InvalidStateError(
                f"prescription {prescription_id} expired on"
                f" {prescription['expires_on']}; a new prescription is needed"
            )
        if prescription["quantity_remaining"] <= 0:
            raise InvalidStateError(
                f"prescription {prescription_id} has no authorised quantity"
                " remaining; a new prescription is needed"
            )
        if quantity is not None and quantity > prescription["quantity_prescribed"]:
            raise ValidationError(
                f"a refill may not exceed the {prescription['quantity_prescribed']}"
                f" {prescription['unit']} prescribed per fill"
            )
        request_id = insert_or_conflict(
            store,
            "INSERT INTO refill_requests (prescription_id, requested_by,"
            " channel, requested_at, quantity_requested, status, notes,"
            " created_by, created_at) VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?)",
            (
                prescription_id,
                requester,
                channel,
                stamp,
                quantity,
                clean_notes,
                actor,
                now_iso(),
            ),
            conflict=f"prescription {prescription_id} already has a pending refill request",
        )
        audit_now(store, actor, "request", "refill_request", request_id, channel)
    return get_refill_request(store, request_id)


def list_refill_requests(
    store: Store,
    *,
    prescription_id: int | None = None,
    status: str | None = None,
    limit: int = 200,
) -> list[RefillRequest]:
    if prescription_id is not None:
        get_prescription(store, prescription_id)
    require_choice(status, REFILL_STATUSES, field="status", include_value=False)
    return fetch_filtered(
        store,
        REFILL_SELECT,
        {
            "prescription_id": ("r.prescription_id = :prescription_id", prescription_id),
            "status": ("r.status = :status", status),
        },
        order="r.requested_at, r.id",
        convert=refill_request_from_row,
        limit=limit,
    )


def decide_refill_request(
    store: Store,
    *,
    actor: str,
    refill_request_id: int,
    decided_by: int,
    new_status: str,
    decided_at: str | None = None,
    reason: str | None = None,
) -> RefillRequest:
    """Approve or refuse a pending request; the decider is a vet."""
    actor = require_actor(actor)
    require_choice(new_status, ("approved", "refused"), field="status", include_value=False)
    stamp = past_instant_or_now(decided_at, field="decided at")
    clean_reason = optional_text(reason, field="reason", max_length=300)
    if new_status == "refused" and clean_reason is None:
        raise ValidationError("refusing a refill request requires a reason")
    with store.transaction():
        request = get_refill_request(store, refill_request_id)
        require_active_veterinarian(store, decided_by)
        require_transition(
            TRANSITIONS, f"refill request {refill_request_id}", request["status"], new_status
        )
        if stamp < request["requested_at"]:
            raise ValidationError("decided at must not be before the request was made")
        if new_status == "approved":
            prescription = get_prescription(store, request["prescription_id"])
            if prescription["status"] != "active" or prescription["expires_on"] < stamp[:10]:
                raise InvalidStateError(
                    f"prescription {request['prescription_id']} is"
                    f" {prescription['effective_status']}; the refill cannot"
                    " be approved against it"
                )
        store.connection.execute(
            "UPDATE refill_requests SET status = ?, decided_by = ?,"
            " decided_at = ?, decision_reason = ? WHERE id = ?",
            (new_status, decided_by, stamp, clean_reason, refill_request_id),
        )
        audit_status(store, actor, "refill_request", refill_request_id, "pending", new_status)
    return get_refill_request(store, refill_request_id)


def require_approved_refill(store: Store, refill_request_id: int, prescription_id: int) -> None:
    """The refill a fill claims to fulfil must be approved and unfilled."""
    require_positive_id(refill_request_id, field="refill request id")
    row = store.connection.execute(
        "SELECT prescription_id, status, dispensing_event_id" " FROM refill_requests WHERE id = ?",
        (refill_request_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"refill request {refill_request_id} does not exist")
    if int(row["prescription_id"]) != prescription_id:
        raise ValidationError(f"refill request {refill_request_id} is for a different prescription")
    if row["status"] != "approved":
        raise InvalidStateError(
            f"refill request {refill_request_id} is {row['status']};"
            " only an approved request can be fulfilled"
        )
    if row["dispensing_event_id"] is not None:
        raise InvalidStateError(
            f"refill request {refill_request_id} was already fulfilled"
            f" by dispensing event {row['dispensing_event_id']}"
        )
