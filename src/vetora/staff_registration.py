"""Professional registration of clinical staff.

One row is one staff member's standing with one professional body.
The number is unique per body network-wide and at most one row per
staff member and body is active, so "is she currently registered?"
always has one answer per body; lapsed and suspended rows are the
history. Renewal moves ``renews_on`` forward and reactivates a
lapsed registration, but never a suspended one - suspension is the
body's decision, and only an explicit status change (recording the
body's reinstatement) lifts it.

Registration standing is reported, not silently enforced at the
clinical boundary: the actor name is attribution, not identity
(see SECURITY.md), so this module cannot honestly block a clinical
mutation in another person's name. The quality checks flag lapsed
or suspended staff with recent clinical activity instead.
"""

from __future__ import annotations

from vetora.branches import branch_filter_id
from vetora.common import (
    fetch_filtered,
    insert_created,
    mutation,
    now_iso,
    result_getter,
)
from vetora.common_guards import apply_transition, audit_status
from vetora.errors import ConflictError, InvalidStateError, ValidationError
from vetora.registry import require_active_staff
from vetora.results_cpd import (
    StaffRegistration,
    registration_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_date,
    parse_past_date,
    require_choice,
    require_positive_id,
    require_text,
    utc_today,
)

REGISTRATION_STATUSES = ("active", "lapsed", "suspended")
REGISTRATION_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "active": ("lapsed", "suspended"),
    "lapsed": ("active", "suspended"),
    "suspended": ("active", "lapsed"),
}

REGISTRATION_SELECT = (
    "SELECT r.id, r.staff_id, s.full_name AS staff_name, s.role AS staff_role,"
    " s.branch_id, b.code AS branch_code, r.body, r.registration_number,"
    " r.registered_on, r.renews_on, r.status, r.status_reason,"
    " r.created_by, r.created_at FROM staff_registrations r"
    " JOIN staff s ON s.id = r.staff_id JOIN branches b ON b.id = s.branch_id"
)


def _clean_reason(status: str, reason: str | None) -> str | None:
    cleaned = optional_text(reason, field="status reason", max_length=300)
    if status == "suspended" and cleaned is None:
        raise ValidationError("a suspended registration requires a status reason")
    if status == "active" and cleaned is not None:
        raise ValidationError("an active registration carries no status reason")
    return cleaned


def create_registration(
    store: Store,
    *,
    actor: str,
    staff_id: int,
    body: str,
    registration_number: str,
    registered_on: str,
    renews_on: str,
    status: str = "active",
    status_reason: str | None = None,
) -> StaffRegistration:
    with mutation(store, actor) as actor:
        require_positive_id(staff_id, field="staff id")
        clean_body = require_text(body, field="registration body", max_length=80)
        clean_number = require_text(registration_number, field="registration number", max_length=64)
        registered = parse_past_date(registered_on, field="registered on")
        renews = parse_date(renews_on, field="renews on")
        if renews <= registered:
            raise ValidationError("renews on must be after registered on")
        require_choice(status, REGISTRATION_STATUSES, field="status")
        reason = _clean_reason(status, status_reason)
        require_active_staff(store, staff_id)
        clash = store.connection.execute(
            "SELECT staff_id FROM staff_registrations"
            " WHERE body = ? AND registration_number = ?",
            (clean_body, clean_number),
        ).fetchone()
        if clash is not None:
            raise ConflictError(
                f"registration {clean_number} with {clean_body} already exists"
                f" for staff member {int(clash[0])}"
            )
        if status == "active":
            active = store.connection.execute(
                "SELECT id FROM staff_registrations"
                " WHERE staff_id = ? AND body = ? AND status = 'active'",
                (staff_id, clean_body),
            ).fetchone()
            if active is not None:
                raise ConflictError(
                    f"staff member {staff_id} already has an active registration"
                    f" with {clean_body} (registration {int(active[0])})"
                )
        registration_id = insert_created(
            store,
            "INSERT INTO staff_registrations (staff_id, body, registration_number,"
            " registered_on, renews_on, status, status_reason, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                staff_id,
                clean_body,
                clean_number,
                registered.isoformat(),
                renews.isoformat(),
                status,
                reason,
                actor,
                now_iso(),
            ),
            actor=actor,
            entity="staff_registration",
            detail=f"{clean_body} {clean_number}",
            conflict=f"registration {clean_number} with {clean_body} already exists",
        )
    return get_registration(store, registration_id)


get_registration = result_getter(
    REGISTRATION_SELECT,
    "r",
    "staff registration",
    registration_from_row,
    id_field="registration id",
)


def list_registrations(
    store: Store,
    *,
    staff_id: int | None = None,
    status: str | None = None,
    body: str | None = None,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[StaffRegistration]:
    if staff_id is not None:
        require_positive_id(staff_id, field="staff id")
    require_choice(status, REGISTRATION_STATUSES, field="status")
    clean_body = optional_text(body, field="registration body", max_length=80)
    return fetch_filtered(
        store,
        REGISTRATION_SELECT,
        {
            "staff_id": ("r.staff_id = :staff_id", staff_id),
            "status": ("r.status = :status", status),
            "body": ("r.body = :body", clean_body),
            "branch_id": ("s.branch_id = :branch_id", branch_filter_id(store, branch)),
        },
        order="r.renews_on, s.full_name, r.id",
        convert=registration_from_row,
        limit=limit,
    )


def change_registration_status(
    store: Store,
    *,
    actor: str,
    registration_id: int,
    new_status: str,
    status_reason: str | None = None,
) -> StaffRegistration:
    with mutation(store, actor) as actor:
        require_choice(new_status, REGISTRATION_STATUSES, field="status")
        reason = _clean_reason(new_status, status_reason)
        current = get_registration(store, registration_id)
        apply_transition(
            store,
            actor=actor,
            entity="staff_registration",
            record_id=registration_id,
            label=f"registration {registration_id}",
            current=current["status"],
            transitions=REGISTRATION_TRANSITIONS,
            new_status=new_status,
            update_sql=(
                "UPDATE staff_registrations SET status = ?, status_reason = ? WHERE id = ?"
            ),
            update_params=(new_status, reason, registration_id),
        )
    return get_registration(store, registration_id)


def renew_registration(
    store: Store, *, actor: str, registration_id: int, renews_on: str
) -> StaffRegistration:
    """Extend standing to a new renewal date; reactivates if lapsed."""
    with mutation(store, actor) as actor:
        renews = parse_date(renews_on, field="renews on")
        current = get_registration(store, registration_id)
        if current["status"] == "suspended":
            raise InvalidStateError(
                f"registration {registration_id} is suspended and cannot be renewed;"
                " record the body's reinstatement as a status change first"
            )
        if renews.isoformat() <= current["renews_on"]:
            raise ValidationError(
                f"new renews on must be after the current renewal date {current['renews_on']}"
            )
        if renews <= utc_today():
            raise ValidationError("new renews on must be in the future")
        store.connection.execute(
            "UPDATE staff_registrations SET renews_on = ?, status = 'active',"
            " status_reason = NULL WHERE id = ?",
            (renews.isoformat(), registration_id),
        )
        audit_status(
            store, actor, "staff_registration", registration_id, current["status"], "active"
        )
    return get_registration(store, registration_id)
