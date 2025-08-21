"""Body care: cremation, burial, collection and donation arrangements.

One arrangement per death, made at or after it. The type decides the
lifecycle, always forward-only with a stamp per step and no step
predating the one before: an individual cremation goes ``arranged ->
collected_by_provider -> cremated -> ashes_returned`` (ashes return
exists only there, with how and to whom), a communal cremation ends
``completed`` after cremation, burial and donation are collected then
completed, and a client collection completes straight from arranged
when the client takes the body. Keepsake flags (paw print, a named
keepsake) and the quoted fee ride on the arrangement; the provider
name is optional because burial and client collection may have none.

The overdue lists and summaries live in
``vetora.end_of_life_reporting``.
"""

from __future__ import annotations

from vetora.branches import branch_filter_id
from vetora.common import (
    audit_now,
    audit_status,
    fetch_limited,
    insert_or_conflict,
    now_iso,
    require_transition,
    result_getter,
)
from vetora.end_of_life import actual_stamp, get_euthanasia_record
from vetora.errors import InvalidStateError, ValidationError
from vetora.money import parse_cents, require_non_negative
from vetora.results_end_of_life import BodyCareArrangement, body_care_from_row
from vetora.store import Store
from vetora.validation import (
    optional_text,
    require_actor,
    require_choice,
)

ARRANGEMENT_TYPES = (
    "individual_cremation",
    "communal_cremation",
    "burial",
    "client_collection",
    "donation",
)
STATUSES = (
    "arranged",
    "collected_by_provider",
    "cremated",
    "ashes_returned",
    "completed",
)
ASHES_RETURN_METHODS = ("collected_by_client", "posted", "hand_delivered")
MAX_FEE_CENTS = 10_000_000

# Each type's forward path; burial may also complete straight from
# arranged (buried without a provider collection).
_PATHS: dict[str, tuple[str, ...]] = {
    "individual_cremation": (
        "arranged",
        "collected_by_provider",
        "cremated",
        "ashes_returned",
    ),
    "communal_cremation": ("arranged", "collected_by_provider", "cremated", "completed"),
    "burial": ("arranged", "collected_by_provider", "completed"),
    "client_collection": ("arranged", "completed"),
    "donation": ("arranged", "collected_by_provider", "completed"),
}
TRANSITIONS: dict[str, dict[str, tuple[str, ...]]] = {
    kind: {
        status: (
            *((path[index + 1],) if index + 1 < len(path) else ()),
            *(("completed",) if kind == "burial" and status == "arranged" else ()),
        )
        for index, status in enumerate(path)
    }
    for kind, path in _PATHS.items()
}
_STAMP_COLUMNS = {
    "collected_by_provider": "collected_at",
    "cremated": "cremated_at",
    "ashes_returned": "ashes_returned_at",
    "completed": "completed_at",
}

BODY_CARE_SELECT = (
    "SELECT c.id, c.euthanasia_record_id, e.animal_id,"
    " a.name AS animal_name, e.owner_id, o.full_name AS owner_name,"
    " e.branch_id, b.code AS branch_code, e.performed_at,"
    " c.arrangement_type, c.provider_name, c.status, c.arranged_at,"
    " c.collected_at, c.cremated_at, c.ashes_returned_at,"
    " c.ashes_return_method, c.ashes_returned_to, c.completed_at,"
    " c.paw_print_requested, c.keepsake_requested,"
    " c.keepsake_description, c.fee_cents, c.notes, c.created_by,"
    " c.created_at FROM body_care_arrangements c"
    " JOIN euthanasia_records e ON e.id = c.euthanasia_record_id"
    " JOIN animals a ON a.id = e.animal_id"
    " JOIN owners o ON o.id = e.owner_id"
    " JOIN branches b ON b.id = e.branch_id"
)


def _fee_cents(fee: str | None) -> int | None:
    if fee is None:
        return None
    cents = require_non_negative(parse_cents(fee, field="fee"), field="fee")
    if cents > MAX_FEE_CENTS:
        raise ValidationError("fee must be at most 100000.00")
    return cents


def arrange_body_care(
    store: Store,
    *,
    actor: str,
    euthanasia_record_id: int,
    arrangement_type: str,
    provider_name: str | None = None,
    arranged_at: str | None = None,
    paw_print_requested: bool = False,
    keepsake_requested: bool = False,
    keepsake_description: str | None = None,
    fee: str | None = None,
    notes: str | None = None,
) -> BodyCareArrangement:
    actor = require_actor(actor)
    require_choice(arrangement_type, ARRANGEMENT_TYPES, field="arrangement type")
    clean_provider = optional_text(provider_name, field="provider name", max_length=200)
    clean_keepsake = optional_text(
        keepsake_description, field="keepsake description", max_length=300
    )
    if clean_keepsake is not None and not keepsake_requested:
        raise ValidationError("a keepsake description needs a keepsake request")
    clean_notes = optional_text(notes, field="notes", max_length=1000)
    fee_cents = _fee_cents(fee)
    stamp = actual_stamp(arranged_at, field="arranged at") if arranged_at else now_iso()
    with store.transaction():
        death = get_euthanasia_record(store, euthanasia_record_id)
        if stamp < death["performed_at"]:
            raise ValidationError("body care cannot be arranged before the death it follows")
        arrangement_id = insert_or_conflict(
            store,
            "INSERT INTO body_care_arrangements (euthanasia_record_id,"
            " arrangement_type, provider_name, status, arranged_at,"
            " paw_print_requested, keepsake_requested, keepsake_description,"
            " fee_cents, notes, created_by, created_at)"
            " VALUES (?, ?, ?, 'arranged', ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                euthanasia_record_id,
                arrangement_type,
                clean_provider,
                stamp,
                1 if paw_print_requested else 0,
                1 if keepsake_requested else 0,
                clean_keepsake,
                fee_cents,
                clean_notes,
                actor,
                now_iso(),
            ),
            conflict=f"euthanasia record {euthanasia_record_id} already has"
            " a body care arrangement",
        )
        audit_now(store, actor, "arrange", "body_care", arrangement_id, arrangement_type)
    return get_body_care(store, arrangement_id)


get_body_care = result_getter(
    BODY_CARE_SELECT, "c", "body care arrangement", body_care_from_row, id_field="arrangement id"
)


def list_body_care(
    store: Store,
    *,
    euthanasia_record_id: int | None = None,
    branch: str | int | None = None,
    arrangement_type: str | None = None,
    status: str | None = None,
    provider_name: str | None = None,
    limit: int = 200,
) -> list[BodyCareArrangement]:
    require_choice(arrangement_type, ARRANGEMENT_TYPES, field="arrangement type")
    require_choice(status, STATUSES, field="status")
    if euthanasia_record_id is not None:
        get_euthanasia_record(store, euthanasia_record_id)
    branch_id = branch_filter_id(store, branch)
    clean_provider = optional_text(provider_name, field="provider name", max_length=200)
    return fetch_limited(
        store,
        BODY_CARE_SELECT + " WHERE (? IS NULL OR c.euthanasia_record_id = ?)"
        " AND (? IS NULL OR e.branch_id = ?)"
        " AND (? IS NULL OR c.arrangement_type = ?)"
        " AND (? IS NULL OR c.status = ?)"
        " AND (? IS NULL OR c.provider_name = ?)"
        " ORDER BY c.arranged_at, c.id",
        (
            euthanasia_record_id,
            euthanasia_record_id,
            branch_id,
            branch_id,
            arrangement_type,
            arrangement_type,
            status,
            status,
            clean_provider,
            clean_provider,
        ),
        body_care_from_row,
        limit,
    )


def transition_body_care(
    store: Store,
    *,
    actor: str,
    arrangement_id: int,
    new_status: str,
    at: str | None = None,
    ashes_return_method: str | None = None,
    ashes_returned_to: str | None = None,
) -> BodyCareArrangement:
    actor = require_actor(actor)
    require_choice(new_status, STATUSES, field="status")
    require_choice(ashes_return_method, ASHES_RETURN_METHODS, field="ashes return method")
    clean_returned_to = optional_text(ashes_returned_to, field="ashes returned to", max_length=200)
    if new_status != "ashes_returned" and (
        ashes_return_method is not None or clean_returned_to is not None
    ):
        raise ValidationError("ashes return details belong to returning ashes only")
    stamp = actual_stamp(at, field="at") if at is not None else now_iso()
    with store.transaction():
        arrangement = get_body_care(store, arrangement_id)
        require_transition(
            TRANSITIONS[arrangement["arrangement_type"]],
            f"body care arrangement {arrangement_id} ({arrangement['arrangement_type']})",
            arrangement["status"],
            new_status,
        )
        # No step predates the latest stamp already on the record.
        previous = max(
            stamp_value
            for stamp_value in (
                arrangement["arranged_at"],
                arrangement["collected_at"],
                arrangement["cremated_at"],
            )
            if stamp_value is not None
        )
        if stamp < previous:
            raise InvalidStateError(
                f"body care arrangement {arrangement_id} reached"
                f" {arrangement['status']} at {previous};"
                f" {new_status} cannot predate it"
            )
        column = _STAMP_COLUMNS[new_status]
        # Column names come from the closed map above, never input.
        store.connection.execute(
            f"UPDATE body_care_arrangements SET status = ?, {column} = ?,"  # noqa: S608
            " ashes_return_method = COALESCE(?, ashes_return_method),"
            " ashes_returned_to = COALESCE(?, ashes_returned_to) WHERE id = ?",
            (new_status, stamp, ashes_return_method, clean_returned_to, arrangement_id),
        )
        audit_status(store, actor, "body_care", arrangement_id, arrangement["status"], new_status)
    return get_body_care(store, arrangement_id)
