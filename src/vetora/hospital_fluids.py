"""Fluid therapy orders: one fluid type at one rate over an interval.

An order starts inside the admission window, ordered by an active
veterinarian, at 1-2000 ml per hour, with an optional planned end.
The same fluid type cannot run twice over overlapping half-open
intervals for one admission - two bags of the same fluid at once is
a charting error, while different fluids may run together. Stopping
or completing an order stamps who closed it and when; the volume
given derives from rate and duration in the result converter.
"""

from __future__ import annotations

from vetora.common import (
    audit_now,
    audit_status,
    fetch_results,
    insert_row,
    now_iso,
    result_getter,
)
from vetora.errors import ConflictError, InvalidStateError, ValidationError
from vetora.hospital import get_admission, require_open_admission
from vetora.registry import require_active_staff, require_active_veterinarian
from vetora.results_hospital import FluidOrder, fluid_order_from_row
from vetora.store import Store
from vetora.validation import (
    format_instant,
    instant_or_now,
    parse_instant,
    require_actor,
    require_bounded_int,
    require_choice,
    require_limit,
)

FLUID_TYPES = (
    "lactated_ringers",
    "normal_saline",
    "dextrose_saline",
    "dextrose_5",
    "plasma",
    "whole_blood",
    "other",
)
FLUID_STATUSES = ("active", "stopped", "completed")
MAX_RATE_ML_PER_HOUR = 2000
FLUID_SELECT = (
    "SELECT f.id, f.admission_id, f.fluid_type, f.rate_ml_per_hour,"
    " f.starts_at, f.ends_at, f.status, f.ordered_by,"
    " s.full_name AS ordered_by_name, f.stopped_by, f.stopped_at,"
    " f.created_by, f.created_at FROM fluid_orders f"
    " JOIN staff s ON s.id = f.ordered_by"
)


def start_fluid_order(
    store: Store,
    *,
    actor: str,
    admission_id: int,
    fluid_type: str,
    rate_ml_per_hour: int,
    ordered_by: int,
    starts_at: str | None = None,
    ends_at: str | None = None,
) -> FluidOrder:
    actor = require_actor(actor)
    require_choice(fluid_type, FLUID_TYPES, field="fluid type", include_value=False)
    rate = require_bounded_int(
        rate_ml_per_hour, field="rate ml per hour", minimum=1, maximum=MAX_RATE_ML_PER_HOUR
    )
    stamp = instant_or_now(starts_at, field="starts at")
    if stamp > now_iso():
        raise ValidationError("starts at must not be in the future")
    end = format_instant(parse_instant(ends_at, field="ends at")) if ends_at else None
    if end is not None and end <= stamp:
        raise ValidationError("ends at must be after starts at")
    with store.transaction():
        admission = require_open_admission(store, admission_id)
        if stamp < admission["admitted_at"]:
            raise ValidationError("starts at must not be before admission")
        require_active_veterinarian(store, ordered_by)
        clash = store.connection.execute(
            "SELECT id FROM fluid_orders WHERE admission_id = ? AND fluid_type = ?"
            " AND starts_at < COALESCE(?, '9999-12-31T23:59:59Z')"
            " AND COALESCE(stopped_at, ends_at, '9999-12-31T23:59:59Z') > ?"
            " ORDER BY starts_at, id LIMIT 1",
            (admission_id, fluid_type, end, stamp),
        ).fetchone()
        if clash is not None:
            raise ConflictError(
                f"fluid order {clash['id']} already runs {fluid_type}"
                f" for admission {admission_id} in that window"
            )
        order_id = insert_row(
            store,
            "INSERT INTO fluid_orders (admission_id, fluid_type, rate_ml_per_hour,"
            " starts_at, ends_at, status, ordered_by, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?)",
            (admission_id, fluid_type, rate, stamp, end, ordered_by, actor, now_iso()),
        )
        audit_now(store, actor, "create", "fluid_order", order_id, fluid_type)
    return get_fluid_order(store, order_id)


get_fluid_order = result_getter(
    FLUID_SELECT,
    where=" WHERE f.id = ?",
    id_field="fluid order id",
    label="fluid order",
    convert=fluid_order_from_row,
)


def stop_fluid_order(
    store: Store,
    *,
    actor: str,
    fluid_order_id: int,
    stopped_by: int,
    at: str | None = None,
    completed: bool = False,
) -> FluidOrder:
    actor = require_actor(actor)
    if not isinstance(completed, bool):
        raise ValidationError("completed must be true or false")
    stamp = instant_or_now(at, field="at")
    if stamp > now_iso():
        raise ValidationError("at must not be in the future")
    with store.transaction():
        order = get_fluid_order(store, fluid_order_id)
        if order["status"] != "active":
            raise InvalidStateError(f"fluid order {fluid_order_id} is already {order['status']}")
        if stamp < order["starts_at"]:
            raise ValidationError("at must not be before the fluid order starts")
        require_active_staff(store, stopped_by)
        new_status = "completed" if completed else "stopped"
        store.connection.execute(
            "UPDATE fluid_orders SET status = ?, stopped_by = ?, stopped_at = ? WHERE id = ?",
            (new_status, stopped_by, stamp, fluid_order_id),
        )
        audit_status(
            store,
            actor=actor,
            entity="fluid_order",
            entity_id=fluid_order_id,
            current="active",
            new_status=new_status,
        )
    return get_fluid_order(store, fluid_order_id)


def list_fluid_orders(
    store: Store, *, admission_id: int, status: str | None = None, limit: int = 200
) -> list[FluidOrder]:
    require_choice(status, FLUID_STATUSES, field="status", include_value=False)
    require_limit(limit)
    get_admission(store, admission_id)
    return fetch_results(
        store,
        FLUID_SELECT + " WHERE f.admission_id = ? AND (? IS NULL OR f.status = ?)"
        " ORDER BY f.starts_at, f.id LIMIT ?",
        (admission_id, status, status, limit),
        convert=fluid_order_from_row,
    )
