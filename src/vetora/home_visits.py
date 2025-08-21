"""Home visits: scheduling, listing, upcoming and follow-up lists.

A home visit sends one active staff member - veterinarian, nurse or
receptionist, whoever the visit needs - to one animal at the client's
address, dispatched from a branch (the staff member's home branch
unless another active branch is named). The client is derived from
the animal: naming a different owner refuses, because the visit is
to that animal's household. The address snapshots the owner's address
on file unless the caller gives the visit address explicitly, so a
later house move never rewrites where a past visit happened; with no
address either way scheduling refuses rather than sending someone
nowhere.

The window occupies the staff member and the animal under the shared
conflict rule (``vetora.resource_conflicts``): a home visit cannot
double-book an appointment, surgery case or tele consult, nor they
it; cancelled and no-show visits free the window, completed ones
keep it. Lifecycle and workload live in ``home_visit_lifecycle`` and
``home_visit_reporting``.
"""

from __future__ import annotations

from datetime import timedelta
from typing import cast

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import (
    audit_now,
    fetch_limited,
    fetch_overdue,
    insert_row,
    now_iso,
    result_getter,
)
from vetora.errors import ValidationError
from vetora.money import parse_cents, require_non_negative
from vetora.registry import (
    get_animal,
    get_owner,
    get_staff,
    require_active_staff,
    require_living_animal,
)
from vetora.resource_conflicts import refuse_resource_conflicts
from vetora.results_home_visits import HomeVisit, OverdueFollowUp, home_visit_from_row
from vetora.store import Store
from vetora.validation import (
    format_instant,
    optional_text,
    parse_instant,
    require_actor,
    require_bounded_int,
    require_choice,
    require_limit,
    require_text,
)

STATUSES = ("scheduled", "en_route", "in_progress", "completed", "cancelled", "no_show")
TERMINAL_STATUSES = ("completed", "cancelled", "no_show")
MIN_WINDOW_MINUTES = 15
MAX_WINDOW_MINUTES = 12 * 60
MAX_TRAVEL_METRES = 500_000
MAX_TRAVEL_MINUTES = 720
MAX_FEE_CENTS = 10_000_000
MAX_UPCOMING_DAYS = 366

HOME_VISIT_SELECT = (
    "SELECT v.id, v.animal_id, a.name AS animal_name, a.species,"
    " v.owner_id, o.full_name AS owner_name, o.email AS owner_email,"
    " v.branch_id, b.code AS branch_code, v.staff_id,"
    " s.full_name AS staff_name, s.role AS staff_role, v.reason,"
    " v.visit_address, v.address_notes, v.scheduled_start,"
    " v.scheduled_end, v.status, v.travel_distance_metres,"
    " v.travel_minutes, v.visit_fee_cents, v.notes, v.departed_at,"
    " v.arrived_at, v.completed_at, v.status_reason, oc.findings,"
    " COALESCE(oc.follow_up_required, 0) AS follow_up_required,"
    " oc.follow_up_by, oc.recorded_by AS outcome_recorded_by,"
    " rs.full_name AS outcome_recorded_by_name,"
    " oc.recorded_at AS outcome_recorded_at, v.created_by, v.created_at"
    " FROM home_visits v JOIN animals a ON a.id = v.animal_id"
    " JOIN owners o ON o.id = v.owner_id"
    " JOIN branches b ON b.id = v.branch_id"
    " JOIN staff s ON s.id = v.staff_id"
    " LEFT JOIN home_visit_outcomes oc ON oc.home_visit_id = v.id"
    " LEFT JOIN staff rs ON rs.id = oc.recorded_by"
)


def _optional_bounded(value: int | None, *, field: str, maximum: int) -> int | None:
    if value is None:
        return None
    return require_bounded_int(value, field=field, minimum=0, maximum=maximum)


def validate_travel(
    travel_distance_metres: int | None, travel_minutes: int | None
) -> tuple[int | None, int | None]:
    """Optional travel figures, bounded; booleans are not distances."""
    return (
        _optional_bounded(
            travel_distance_metres, field="travel distance metres", maximum=MAX_TRAVEL_METRES
        ),
        _optional_bounded(travel_minutes, field="travel minutes", maximum=MAX_TRAVEL_MINUTES),
    )


def _fee_cents(visit_fee: str | None) -> int | None:
    if visit_fee is None:
        return None
    cents = require_non_negative(parse_cents(visit_fee, field="visit fee"), field="visit fee")
    if cents > MAX_FEE_CENTS:
        raise ValidationError("visit fee must be at most 100000.00")
    return cents


def schedule_home_visit(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    staff_id: int,
    scheduled_start: str,
    scheduled_end: str,
    reason: str,
    owner_id: int | None = None,
    branch: str | int | None = None,
    visit_address: str | None = None,
    address_notes: str | None = None,
    travel_distance_metres: int | None = None,
    travel_minutes: int | None = None,
    visit_fee: str | None = None,
    notes: str | None = None,
) -> HomeVisit:
    actor = require_actor(actor)
    clean_reason = require_text(reason, field="reason", max_length=300)
    clean_address = optional_text(visit_address, field="visit address", max_length=500)
    clean_address_notes = optional_text(address_notes, field="address notes", max_length=500)
    clean_notes = optional_text(notes, field="notes", max_length=1000)
    distance, minutes = validate_travel(travel_distance_metres, travel_minutes)
    fee_cents = _fee_cents(visit_fee)
    start = parse_instant(scheduled_start, field="scheduled start")
    end = parse_instant(scheduled_end, field="scheduled end")
    if end <= start:
        raise ValidationError("scheduled end must be after scheduled start")
    window_minutes = (end - start).total_seconds() / 60
    if not MIN_WINDOW_MINUTES <= window_minutes <= MAX_WINDOW_MINUTES:
        raise ValidationError(
            f"scheduled window must be between {MIN_WINDOW_MINUTES} minutes and 12 hours"
        )
    with store.transaction():
        animal = get_animal(store, animal_id)
        require_living_animal(store, animal_id, what="home visit")
        if owner_id is not None and owner_id != animal["owner_id"]:
            raise ValidationError(
                f"owner {owner_id} is not the owner of animal {animal_id};"
                " a home visit goes to the animal's own household"
            )
        owner = get_owner(store, animal["owner_id"])
        address = clean_address or optional_text(
            owner["address"], field="visit address", max_length=500
        )
        if address is None:
            raise ValidationError(
                f"visit address is required: owner {owner['id']} has no address on file"
            )
        member = require_active_staff(store, staff_id)
        site = resolve_branch(
            store, branch if branch is not None else member["branch_id"], require_active=True
        )
        # No room is occupied; -1 can never match a real room id, so
        # only the staff and animal arms of the check can fire.
        refuse_resource_conflicts(
            store,
            animal_id=animal_id,
            room_id=-1,
            staff=((staff_id, "staff member"),),
            start=start,
            end=end,
        )
        visit_id = insert_row(
            store,
            "INSERT INTO home_visits (animal_id, owner_id, branch_id, staff_id,"
            " reason, visit_address, address_notes, scheduled_start,"
            " scheduled_end, status, travel_distance_metres, travel_minutes,"
            " visit_fee_cents, notes, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'scheduled', ?, ?, ?, ?, ?, ?)",
            (
                animal_id,
                animal["owner_id"],
                site["id"],
                staff_id,
                clean_reason,
                address,
                clean_address_notes,
                format_instant(start),
                format_instant(end),
                distance,
                minutes,
                fee_cents,
                clean_notes,
                actor,
                now_iso(),
            ),
        )
        audit_now(store, actor, "schedule", "home_visit", visit_id, clean_reason)
    return get_home_visit(store, visit_id)


get_home_visit = result_getter(
    HOME_VISIT_SELECT, "v", "home visit", home_visit_from_row, id_field="visit id"
)


def list_home_visits(
    store: Store,
    *,
    animal_id: int | None = None,
    staff_id: int | None = None,
    branch: str | int | None = None,
    status: str | None = None,
    limit: int = 200,
) -> list[HomeVisit]:
    require_choice(status, STATUSES, field="status", include_value=False)
    if animal_id is not None:
        get_animal(store, animal_id)
    if staff_id is not None:
        get_staff(store, staff_id)
    branch_id = branch_filter_id(store, branch)
    return fetch_limited(
        store,
        HOME_VISIT_SELECT + " WHERE (? IS NULL OR v.animal_id = ?)"
        " AND (? IS NULL OR v.staff_id = ?)"
        " AND (? IS NULL OR v.branch_id = ?)"
        " AND (? IS NULL OR v.status = ?)"
        " ORDER BY v.scheduled_start, v.id",
        (
            animal_id,
            animal_id,
            staff_id,
            staff_id,
            branch_id,
            branch_id,
            status,
            status,
        ),
        home_visit_from_row,
        limit,
    )


def upcoming_home_visits(
    store: Store,
    *,
    as_of: str | None = None,
    days: int = 14,
    limit: int = 200,
) -> list[HomeVisit]:
    """Visits still to happen whose window overlaps the next ``days``.

    ``as_of`` is an instant (now by default): a scheduled or en-route
    visit counts while its window has not yet ended and starts within
    the horizon, so a visit later today and one already being
    travelled to both list, and a stale window that ended unvisited
    does not.
    """
    require_limit(limit)
    require_bounded_int(days, field="days", minimum=1, maximum=MAX_UPCOMING_DAYS)
    moment = parse_instant(as_of, field="as of") if as_of is not None else None
    bound = format_instant(moment) if moment is not None else now_iso()
    horizon = format_instant(
        (moment if moment is not None else parse_instant(bound, field="as of"))
        + timedelta(days=days)
    )
    return fetch_limited(
        store,
        HOME_VISIT_SELECT + " WHERE v.status IN ('scheduled', 'en_route')"
        " AND v.scheduled_end > ? AND v.scheduled_start < ?"
        " ORDER BY v.scheduled_start, v.id",
        (bound, horizon),
        home_visit_from_row,
        limit,
    )


def overdue_follow_ups(
    store: Store, *, as_of: str | None = None, limit: int = 200
) -> list[OverdueFollowUp]:
    """Completed visits whose follow-up date has arrived, oldest first."""
    return cast(
        list[OverdueFollowUp],
        fetch_overdue(
            store,
            HOME_VISIT_SELECT + " WHERE oc.follow_up_required = 1"
            " AND oc.follow_up_by <= :today ORDER BY oc.follow_up_by, v.id",
            {},
            home_visit_from_row,
            as_of=as_of,
            limit=limit,
            due_field="follow_up_by",
            field="follow up by",
        ),
    )
