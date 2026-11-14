"""Inpatient fluid-therapy plans and charted administrations.

A plan is prescribed by an active veterinarian for an animal in
the ward (open admission, living animal - the animal is derived
from the admission, never named separately, so the two cannot
disagree), at a weight-based rate in tenths of a ml/kg/hr judged
against the weight snapshot in tenths of a kg. The implied hourly
volume is capped at the fluid-order ceiling, so a plan and an
order mean the same safe range. Administrations chart what was actually given, by a veterinarian
or nurse; stopping requires the reason, completing is the planned
end. Expected volume and variance derive in the result converter.
"""

from __future__ import annotations

from vetora.common import (
    audit_now,
    fetch_filtered,
    fetch_limited,
    fetch_result,
    insert_created,
    mutating,
    now_iso,
    result_getter,
)
from vetora.common_guards import audit_status
from vetora.errors import InvalidStateError, ValidationError
from vetora.hospital import get_admission, require_open_admission
from vetora.hospital_fluids import FLUID_TYPES, MAX_RATE_ML_PER_HOUR
from vetora.registry import (
    require_active_staff,
    require_active_veterinarian,
    require_living_animal,
)
from vetora.results_fluid import (
    FluidAdministration,
    FluidBalance,
    FluidPlan,
    administration_from_row,
    balance_from_row,
    fluid_plan_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_text,
    past_instant_or_now,
    require_bounded_int,
    require_choice,
    require_text,
)

PLAN_STATUSES = ("active", "completed", "stopped")
ROUTES = ("iv", "sc", "io")
CLINICAL_ROLES = ("veterinarian", "nurse")
MAX_RATE_TENTHS = 1000  # 100.0 ml/kg/hr, a shock rate
MAX_WEIGHT_TENTHS = 20000  # 2000.0 kg
MAX_DAILY_ML = 20000
MAX_VOLUME_ML = 10000

PLAN_SELECT = (
    "SELECT p.id, p.admission_id, p.animal_id, an.name AS animal_name,"
    " c.branch_id, b.code AS branch_code, p.prescribed_by,"
    " s.full_name AS prescribed_by_name, p.fluid_type,"
    " p.rate_ml_per_kg_hr_tenths, p.weight_kg_tenths,"
    " p.dehydration_percent, p.maintenance_ml_per_day,"
    " p.ongoing_losses_ml_per_day, p.started_at, p.status,"
    " p.stopped_by, stopper.full_name AS stopped_by_name,"
    " p.stopped_at, p.stop_reason,"
    " (SELECT COUNT(*) FROM fluid_administrations fa"
    "  WHERE fa.plan_id = p.id) AS administrations,"
    " (SELECT COALESCE(SUM(fa.volume_ml), 0) FROM fluid_administrations fa"
    "  WHERE fa.plan_id = p.id) AS administered_ml,"
    " (SELECT COALESCE(SUM(fa.losses_ml), 0) FROM fluid_administrations fa"
    "  WHERE fa.plan_id = p.id) AS losses_ml,"
    " p.created_by, p.created_at FROM fluid_plans p"
    " JOIN admissions a ON a.id = p.admission_id"
    " JOIN animals an ON an.id = p.animal_id"
    " JOIN ward_cages c ON c.id = a.cage_id"
    " JOIN branches b ON b.id = c.branch_id"
    " JOIN staff s ON s.id = p.prescribed_by"
    " LEFT JOIN staff stopper ON stopper.id = p.stopped_by"
)
ADMINISTRATION_SELECT = (
    "SELECT fa.id, fa.plan_id, p.admission_id, p.animal_id,"
    " fa.recorded_by, s.full_name AS recorded_by_name,"
    " fa.recorded_at, fa.volume_ml, fa.losses_ml, fa.route, fa.notes,"
    " fa.created_by, fa.created_at FROM fluid_administrations fa"
    " JOIN fluid_plans p ON p.id = fa.plan_id"
    " JOIN staff s ON s.id = fa.recorded_by"
)

get_fluid_plan = result_getter(PLAN_SELECT, "p", "fluid plan", fluid_plan_from_row)
get_fluid_administration = result_getter(
    ADMINISTRATION_SELECT, "fa", "fluid administration", administration_from_row
)


def _bounded(value: int, field: str, maximum: int, minimum: int = 0) -> int:
    return require_bounded_int(value, field=field, minimum=minimum, maximum=maximum)


def require_clinical_staff(store: Store, staff_id: int, *, work: str) -> None:
    """An active veterinarian or nurse; the ward-charting guard."""
    member = require_active_staff(store, staff_id)
    if member["role"] not in CLINICAL_ROLES:
        raise ValidationError(
            f"staff member {staff_id} is a {member['role']};"
            f" {work} is veterinarian or nurse work"
        )


@mutating
def prescribe_fluid_plan(
    store: Store,
    *,
    actor: str,
    admission_id: int,
    prescribed_by: int,
    fluid_type: str,
    rate_ml_per_kg_hr_tenths: int,
    weight_kg_tenths: int,
    dehydration_percent: int = 0,
    maintenance_ml_per_day: int = 0,
    ongoing_losses_ml_per_day: int = 0,
    started_at: str | None = None,
) -> FluidPlan:
    require_choice(fluid_type, FLUID_TYPES, field="fluid type", include_value=False)
    rate = _bounded(rate_ml_per_kg_hr_tenths, "rate ml per kg per hour tenths", MAX_RATE_TENTHS, 1)
    weight = _bounded(weight_kg_tenths, "weight kg tenths", MAX_WEIGHT_TENTHS, 1)
    dehydration = _bounded(dehydration_percent, "dehydration percent", 15)
    maintenance = _bounded(maintenance_ml_per_day, "maintenance ml per day", MAX_DAILY_ML)
    losses = _bounded(ongoing_losses_ml_per_day, "ongoing losses ml per day", MAX_DAILY_ML)
    if rate * weight > MAX_RATE_ML_PER_HOUR * 100:
        raise ValidationError(
            f"rate {rate / 10} ml/kg/hr at {weight / 10} kg implies"
            f" {rate * weight / 100} ml per hour, over the"
            f" {MAX_RATE_ML_PER_HOUR} ml per hour ceiling"
        )
    stamp = past_instant_or_now(started_at, field="started at")
    admission = require_open_admission(store, admission_id)
    require_living_animal(store, admission["animal_id"], what="fluid plan")
    if stamp < admission["admitted_at"]:
        raise ValidationError("started at must not be before admission")
    require_active_veterinarian(store, prescribed_by)
    plan_id = insert_created(
        store,
        "INSERT INTO fluid_plans (admission_id, animal_id, prescribed_by,"
        " fluid_type, rate_ml_per_kg_hr_tenths, weight_kg_tenths,"
        " dehydration_percent, maintenance_ml_per_day,"
        " ongoing_losses_ml_per_day, started_at, status, created_by,"
        " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)",
        (
            admission_id,
            admission["animal_id"],
            prescribed_by,
            fluid_type,
            rate,
            weight,
            dehydration,
            maintenance,
            losses,
            stamp,
            actor,
            now_iso(),
        ),
        actor=actor,
        entity="fluid_plan",
        detail=fluid_type,
    )
    return get_fluid_plan(store, plan_id)


def list_fluid_plans(
    store: Store, *, admission_id: int, status: str | None = None, limit: int = 200
) -> list[FluidPlan]:
    require_choice(status, PLAN_STATUSES, field="status", include_value=False)
    get_admission(store, admission_id)
    return fetch_filtered(
        store,
        PLAN_SELECT,
        {
            "admission_id": ("p.admission_id = :admission_id", admission_id),
            "status": ("p.status = :status", status),
        },
        order="p.started_at, p.id",
        convert=fluid_plan_from_row,
        limit=limit,
    )


@mutating
def record_fluid_administration(
    store: Store,
    *,
    actor: str,
    plan_id: int,
    recorded_by: int,
    volume_ml: int,
    route: str = "iv",
    losses_ml: int = 0,
    recorded_at: str | None = None,
    notes: str | None = None,
) -> FluidAdministration:
    require_choice(route, ROUTES, field="route", include_value=False)
    volume = _bounded(volume_ml, "volume ml", MAX_VOLUME_ML, 1)
    losses = _bounded(losses_ml, "losses ml", MAX_VOLUME_ML)
    clean_notes = optional_text(notes, field="notes", max_length=500)
    stamp = past_instant_or_now(recorded_at, field="recorded at")
    plan = get_fluid_plan(store, plan_id)
    if plan["status"] != "active":
        raise InvalidStateError(f"fluid plan {plan_id} is {plan['status']}")
    require_open_admission(store, plan["admission_id"])
    if stamp < plan["started_at"]:
        raise ValidationError("recorded at must not be before the plan starts")
    require_clinical_staff(store, recorded_by, work="fluid administration")
    administration_id = insert_created(
        store,
        "INSERT INTO fluid_administrations (plan_id, recorded_by,"
        " recorded_at, volume_ml, losses_ml, route, notes, created_by,"
        " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (plan_id, recorded_by, stamp, volume, losses, route, clean_notes, actor, now_iso()),
        actor=actor,
        entity="fluid_administration",
        detail=f"{volume} ml {route}",
    )
    return get_fluid_administration(store, administration_id)


def list_fluid_administrations(
    store: Store, *, plan_id: int, limit: int = 200
) -> list[FluidAdministration]:
    get_fluid_plan(store, plan_id)
    return fetch_limited(
        store,
        ADMINISTRATION_SELECT + " WHERE fa.plan_id = ? ORDER BY fa.recorded_at, fa.id",
        (plan_id,),
        administration_from_row,
        limit,
    )


@mutating
def close_fluid_plan(
    store: Store,
    *,
    actor: str,
    plan_id: int,
    stopped_by: int,
    new_status: str,
    reason: str | None = None,
    at: str | None = None,
) -> FluidPlan:
    """Stop (reason required) or complete (planned end) a plan."""
    require_choice(new_status, ("completed", "stopped"), field="status", include_value=False)
    clean_reason = (
        require_text(reason or "", field="stop reason", max_length=500)
        if new_status == "stopped"
        else optional_text(reason, field="stop reason", max_length=500)
    )
    if new_status == "completed" and clean_reason is not None:
        raise ValidationError("a completed plan takes no stop reason; stop it instead")
    stamp = past_instant_or_now(at, field="at")
    plan = get_fluid_plan(store, plan_id)
    if plan["status"] != "active":
        raise InvalidStateError(f"fluid plan {plan_id} is already {plan['status']}")
    if stamp < plan["started_at"]:
        raise ValidationError("at must not be before the plan starts")
    require_clinical_staff(store, stopped_by, work="closing a fluid plan")
    store.connection.execute(
        "UPDATE fluid_plans SET status = ?, stopped_by = ?, stopped_at = ?,"
        " stop_reason = ? WHERE id = ?",
        (new_status, stopped_by, stamp, clean_reason, plan_id),
    )
    audit_status(store, actor, "fluid_plan", plan_id, "active", new_status)
    if clean_reason:
        audit_now(store, actor, "stop", "fluid_plan", plan_id, clean_reason)
    return get_fluid_plan(store, plan_id)


def fluid_balance(store: Store, *, admission_id: int) -> FluidBalance:
    """One admission's fluid balance; zeroes when no plan exists."""
    get_admission(store, admission_id)
    return fetch_result(
        store,
        "SELECT a.id AS admission_id, a.animal_id, an.name AS animal_name,"
        " COUNT(DISTINCT p.id) AS plans,"
        " COUNT(DISTINCT CASE WHEN p.status = 'active' THEN p.id END)"
        "  AS active_plans,"
        " COUNT(fa.id) AS administrations,"
        " COALESCE(SUM(fa.volume_ml), 0) AS administered_ml,"
        " COALESCE(SUM(fa.losses_ml), 0) AS losses_ml,"
        " COALESCE(SUM(fa.volume_ml), 0) - COALESCE(SUM(fa.losses_ml), 0)"
        "  AS net_ml,"
        " COALESCE((SELECT SUM(p2.weight_kg_tenths * p2.dehydration_percent)"
        "  FROM fluid_plans p2 WHERE p2.admission_id = a.id), 0) AS deficit_ml,"
        " COALESCE((SELECT SUM(p3.maintenance_ml_per_day) FROM fluid_plans p3"
        "  WHERE p3.admission_id = a.id AND p3.status = 'active'), 0)"
        "  AS maintenance_ml_per_day,"
        " COALESCE((SELECT SUM(p4.ongoing_losses_ml_per_day)"
        "  FROM fluid_plans p4 WHERE p4.admission_id = a.id"
        "  AND p4.status = 'active'), 0) AS ongoing_losses_ml_per_day"
        " FROM admissions a JOIN animals an ON an.id = a.animal_id"
        " LEFT JOIN fluid_plans p ON p.admission_id = a.id"
        " LEFT JOIN fluid_administrations fa ON fa.plan_id = p.id"
        " WHERE a.id = ? GROUP BY a.id",
        (admission_id,),
        missing=f"admission {admission_id} does not exist",
        convert=balance_from_row,
    )
