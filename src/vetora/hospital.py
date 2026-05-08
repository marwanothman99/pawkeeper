"""Inpatient hospitalisation: ward cages and admissions.

A cage holds up to ``capacity`` animals at once - concurrent
admissions judged half-open by discharge, so an animal admitted at
the instant another leaves fits - but an isolation cage holds
exactly one and is reserved for contagious animals, who may go
nowhere else. An animal has at most one open admission, and no
admission overlapping another of its stays. The attending
veterinarian is active and based at the cage's branch, because the
cage is a physical place and its vet works there. Lifecycle moves
live in ``hospital_lifecycle``; observation charts and fluid orders
in ``hospital_observations`` and ``hospital_fluids``.
"""

from __future__ import annotations

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import (
    audit_now,
    fetch_limited,
    fetch_results,
    insert_or_conflict,
    insert_row,
    mutation,
    now_iso,
    result_getter,
)
from vetora.common_guards import refuse_overweight
from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from vetora.registry import get_animal, require_active_veterinarian, require_living_animal
from vetora.results_hospital import (
    Admission,
    WardCage,
    admission_from_row,
    cage_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_date,
    parse_instant,
    past_instant_or_now,
    require_capacity_weight,
    require_choice,
    require_text,
)

CAGE_KINDS = ("standard", "isolation", "oxygen", "ic")
ADMISSION_STATUSES = ("admitted", "stable", "critical", "discharged", "transferred", "deceased")
OPEN_STATUSES = ("admitted", "stable", "critical")
MAX_CAGE_CAPACITY = 20

CAGE_SELECT = (
    "SELECT c.id, c.branch_id, b.code AS branch_code, c.name, c.kind,"
    " c.capacity, c.max_weight_grams, c.active, c.created_by, c.created_at"
    " FROM ward_cages c JOIN branches b ON b.id = c.branch_id"
)
ADMISSION_SELECT = (
    "SELECT a.id, a.animal_id, an.name AS animal_name, an.species,"
    " a.cage_id, c.name AS cage_name, c.kind AS cage_kind, c.branch_id,"
    " b.code AS branch_code, a.attending_vet_id,"
    " s.full_name AS attending_vet_name, a.admitted_at, a.discharged_at,"
    " a.status, a.reason, a.diagnosis, a.contagious,"
    " a.estimated_discharge_on, a.outcome_reason,"
    " CAST((julianday(COALESCE(a.discharged_at,"
    "   strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))) - julianday(a.admitted_at))"
    "  * 24 AS INTEGER) AS length_of_stay_hours, a.created_by, a.created_at"
    " FROM admissions a JOIN animals an ON an.id = a.animal_id"
    " JOIN ward_cages c ON c.id = a.cage_id JOIN branches b ON b.id = c.branch_id"
    " JOIN staff s ON s.id = a.attending_vet_id"
)


def create_ward_cage(
    store: Store,
    *,
    actor: str,
    kind: str,
    name: str,
    capacity: int,
    max_weight_grams: int | None = None,
    active: bool = True,
    branch: str | int | None = None,
) -> WardCage:
    with mutation(store, actor) as actor:
        clean_name = require_text(name, field="cage name", max_length=80)
        require_choice(kind, CAGE_KINDS, field="cage kind")
        require_capacity_weight(capacity, max_weight_grams, maximum=MAX_CAGE_CAPACITY)
        if kind == "isolation" and capacity != 1:
            raise ValidationError("an isolation cage must have capacity 1")
        if not isinstance(active, bool):
            raise ValidationError("active must be true or false")
        site = resolve_branch(store, branch, require_active=True)
        cage_id = insert_or_conflict(
            store,
            "INSERT INTO ward_cages (branch_id, kind, name, capacity,"
            " max_weight_grams, active, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                site["id"],
                kind,
                clean_name,
                capacity,
                max_weight_grams,
                int(active),
                actor,
                now_iso(),
            ),
            conflict=f"branch {site['code']} already has a ward cage named {clean_name}",
        )
        audit_now(store, actor, "create", "ward_cage", cage_id, f"{kind} {clean_name}")
    return get_ward_cage(store, cage_id)


get_ward_cage = result_getter(CAGE_SELECT, "c", "ward cage", cage_from_row)


def list_ward_cages(
    store: Store,
    *,
    branch: str | int | None = None,
    kind: str | None = None,
    active_only: bool = False,
) -> list[WardCage]:
    require_choice(kind, CAGE_KINDS, field="cage kind", include_value=False)
    branch_id = branch_filter_id(store, branch)
    return fetch_results(
        store,
        CAGE_SELECT + " WHERE (? IS NULL OR c.branch_id = ?)"
        " AND (? IS NULL OR c.kind = ?) AND (? = 0 OR c.active = 1)"
        " ORDER BY b.code, c.kind, c.name, c.id",
        (branch_id, branch_id, kind, kind, int(active_only)),
        convert=cage_from_row,
    )


def admit_animal(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    cage_id: int,
    attending_vet_id: int,
    reason: str,
    diagnosis: str | None = None,
    contagious: bool = False,
    admitted_at: str | None = None,
    estimated_discharge_on: str | None = None,
) -> Admission:
    with mutation(store, actor) as actor:
        clean_reason = require_text(reason, field="reason", max_length=500)
        clean_diagnosis = optional_text(diagnosis, field="diagnosis", max_length=500)
        if not isinstance(contagious, bool):
            raise ValidationError("contagious must be true or false")
        stamp = past_instant_or_now(admitted_at, field="admitted at")
        estimated = None
        if estimated_discharge_on is not None:
            estimated = parse_date(estimated_discharge_on, field="estimated discharge on")
            if estimated < parse_instant(stamp, field="admitted at").date():
                raise ValidationError("estimated discharge on must not be before admission")
        animal = get_animal(store, animal_id)
        require_living_animal(store, animal_id, what="admission")
        cage = get_ward_cage(store, cage_id)
        resolve_branch(store, cage["branch_id"], require_active=True)
        if not cage["active"]:
            raise InvalidStateError(f"ward cage {cage['name']} is inactive")
        vet = require_active_veterinarian(store, attending_vet_id)
        if vet["branch_id"] != cage["branch_id"]:
            raise ValidationError(
                f"cage {cage['name']} is at branch {cage['branch_code']} but"
                f" attending veterinarian {attending_vet_id} is based at"
                f" branch {vet['branch_code']}; inpatients are attended"
                " by a veterinarian based at the ward's branch"
            )
        if contagious and cage["kind"] != "isolation":
            raise ValidationError(
                f"a contagious animal needs an isolation cage, not {cage['kind']}"
                f" cage {cage['name']}"
            )
        if not contagious and cage["kind"] == "isolation":
            raise ValidationError(
                f"isolation cage {cage['name']} is reserved for contagious animals"
            )
        refuse_overweight(
            animal_id=animal_id,
            weight_grams=animal["weight_grams"],
            limit=cage["max_weight_grams"],
            kind="ward cage",
            name=cage["name"],
        )
        clash = store.connection.execute(
            "SELECT id, status FROM admissions WHERE animal_id = ?"
            " AND (discharged_at IS NULL OR discharged_at > ?)"
            " ORDER BY admitted_at, id LIMIT 1",
            (animal_id, stamp),
        ).fetchone()
        if clash is not None:
            raise ConflictError(
                f"animal {animal_id} already has admission {clash['id']}"
                f" ({clash['status']}) overlapping {stamp}"
            )
        occupied = store.connection.execute(
            "SELECT COUNT(*) FROM admissions WHERE cage_id = ?"
            " AND (discharged_at IS NULL OR discharged_at > ?)",
            (cage_id, stamp),
        ).fetchone()[0]
        if int(occupied) >= cage["capacity"]:
            raise ConflictError(
                f"ward cage {cage['name']} is full (capacity {cage['capacity']}) at {stamp}"
            )
        admission_id = insert_row(
            store,
            "INSERT INTO admissions (animal_id, cage_id, attending_vet_id,"
            " admitted_at, status, reason, diagnosis, contagious,"
            " estimated_discharge_on, created_by, created_at)"
            " VALUES (?, ?, ?, ?, 'admitted', ?, ?, ?, ?, ?, ?)",
            (
                animal_id,
                cage_id,
                attending_vet_id,
                stamp,
                clean_reason,
                clean_diagnosis,
                int(contagious),
                estimated.isoformat() if estimated else None,
                actor,
                now_iso(),
            ),
        )
        audit_now(store, actor, "admit", "admission", admission_id, cage["name"])
    return get_admission(store, admission_id)


get_admission = result_getter(ADMISSION_SELECT, "a", "admission", admission_from_row)


def admission_ward_row(store: Store, admission_id: int) -> dict[str, object]:
    """The admission facts cross-domain links judge by, in one place.

    Death recording, triage disposition and critical-care charting
    each validate a linked admission - same animal, still in the
    ward, branch, admitted stamp - from this one row shape instead
    of restating the cage join per domain.
    """
    row = store.connection.execute(
        "SELECT a.animal_id, a.status, a.admitted_at, c.branch_id"
        " FROM admissions a JOIN ward_cages c ON c.id = a.cage_id WHERE a.id = ?",
        (admission_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"admission {admission_id} does not exist")
    return dict(row)


def require_open_admission(store: Store, admission_id: int) -> Admission:
    """An admission still in the ward; terminal ones refuse new care."""
    admission = get_admission(store, admission_id)
    if admission["status"] not in OPEN_STATUSES:
        raise InvalidStateError(
            f"admission {admission_id} is {admission['status']} and no longer in the ward"
        )
    return admission


def list_admissions(
    store: Store,
    *,
    animal_id: int | None = None,
    status: str | None = None,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[Admission]:
    require_choice(status, ADMISSION_STATUSES, field="status", include_value=False)
    branch_id = branch_filter_id(store, branch)
    return fetch_limited(
        store,
        ADMISSION_SELECT + " WHERE (? IS NULL OR a.animal_id = ?)"
        " AND (? IS NULL OR a.status = ?) AND (? IS NULL OR c.branch_id = ?)"
        " ORDER BY a.admitted_at, a.id",
        (animal_id, animal_id, status, status, branch_id, branch_id),
        admission_from_row,
        limit,
    )
