"""Surgery scheduling: procedure catalogue, cases, checklist, lifecycle.

A case occupies four resources at once - surgeon, anaesthetist (a vet
or nurse, never the surgeon), a theatre room (kind ``surgery``) and
the animal - checked through the shared resource-conflict rule, so
appointments and cases cannot double-book each other. The theatre's
branch governs both people: home-branch unless that branch enforces
its rota, when a published shift authorises each in their own role.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from vetora.branches import branch_filter_id, require_same_branch, resolve_branch
from vetora.common import fetch_row, now_iso, row_dict
from vetora.errors import InvalidStateError, ValidationError
from vetora.registry import get_animal, get_room, get_staff, require_active_veterinarian
from vetora.resource_conflicts import SURGERY_BLOCKING_STATUSES, refuse_resource_conflicts
from vetora.results import Room
from vetora.rota import require_rota_coverage
from vetora.scheduling import MAX_MINUTES, MIN_MINUTES
from vetora.store import Store
from vetora.surgery_procedures import get_procedure
from vetora.validation import (
    format_instant,
    parse_instant,
    require_actor,
    require_choice,
    require_limit,
    require_positive_id,
    utc_midnight,
)

CASE_STATUSES = (*SURGERY_BLOCKING_STATUSES, "cancelled", "postponed")
_TEAM_CONTEXT = "surgery happens at the team's home branch"

_CASE_SELECT = (
    "SELECT c.id, c.animal_id, a.name AS animal_name, a.owner_id,"
    " o.full_name AS owner_name, a.weight_grams AS animal_weight_grams,"
    " c.procedure_id, p.code AS procedure_code, p.name AS procedure_name,"
    " p.price_code, c.surgeon_id, s.full_name AS surgeon_name,"
    " c.anaesthetist_id, n.full_name AS anaesthetist_name,"
    " n.role AS anaesthetist_role, c.theatre_room_id, r.name AS theatre_name,"
    " r.branch_id, b.code AS branch_code, c.starts_at, c.ends_at, c.status,"
    " c.fasting_confirmed, c.consent_signed, c.bloodwork_done, c.weight_grams,"
    " c.status_reason, c.post_op_instructions, c.outcome,"
    " c.follow_up_appointment_id, c.created_by, c.created_at, c.admitted_at,"
    " c.anaesthetised_at, c.in_progress_at, c.recovery_at, c.discharged_at"
    " FROM surgery_cases c JOIN animals a ON a.id = c.animal_id"
    " JOIN owners o ON o.id = a.owner_id"
    " JOIN surgery_procedures p ON p.id = c.procedure_id"
    " JOIN staff s ON s.id = c.surgeon_id JOIN staff n ON n.id = c.anaesthetist_id"
    " JOIN rooms r ON r.id = c.theatre_room_id JOIN branches b ON b.id = r.branch_id"
)


def _case_row(row: Any) -> dict[str, Any]:
    case = row_dict(row)
    for key in ("fasting_confirmed", "consent_signed", "bloodwork_done"):
        case[key] = bool(case[key])
    case["effective_weight_grams"] = case["weight_grams"] or case["animal_weight_grams"]
    missing = [
        label
        for label, done in (
            ("fasting", case["fasting_confirmed"]),
            ("consent", case["consent_signed"]),
            ("bloodwork", case["bloodwork_done"]),
            ("weight", case["effective_weight_grams"] is not None),
        )
        if not done
    ]
    case["checklist_missing"] = missing
    case["checklist_complete"] = not missing
    return case


def get_case(store: Store, case_id: int) -> dict[str, Any]:
    require_positive_id(case_id, field="surgery case id")
    row = fetch_row(
        store,
        _CASE_SELECT + " WHERE c.id = ?",
        (case_id,),
        missing=f"surgery case {case_id} does not exist",
    )
    return _case_row(row)


def list_cases(
    store: Store,
    *,
    status: str | None = None,
    animal_id: int | None = None,
    surgeon_id: int | None = None,
    on_date: str | None = None,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    require_choice(status, CASE_STATUSES, field="status")
    require_limit(limit)
    day_start = day_end = None
    if on_date is not None:
        start = utc_midnight(on_date)
        day_start, day_end = format_instant(start), format_instant(start + timedelta(days=1))
    branch_id = branch_filter_id(store, branch)
    return [
        _case_row(row)
        for row in store.connection.execute(
            _CASE_SELECT + " WHERE (:status IS NULL OR c.status = :status)"
            " AND (:animal IS NULL OR c.animal_id = :animal)"
            " AND (:surgeon IS NULL OR c.surgeon_id = :surgeon)"
            " AND (:branch IS NULL OR r.branch_id = :branch)"
            " AND (:day_start IS NULL OR (c.starts_at >= :day_start"
            " AND c.starts_at < :day_end))"
            " ORDER BY c.starts_at, c.id LIMIT :limit",
            {
                "status": status,
                "animal": animal_id,
                "surgeon": surgeon_id,
                "branch": branch_id,
                "day_start": day_start,
                "day_end": day_end,
                "limit": limit,
            },
        ).fetchall()
    ]


def require_surgery_team(
    store: Store,
    *,
    surgeon_id: int,
    anaesthetist_id: int,
    theatre: Room,
    start: Any,
    end: Any,
) -> None:
    """Surgeon/anaesthetist eligibility plus branch or rota authority."""
    if surgeon_id == anaesthetist_id:
        raise ValidationError("the anaesthetist must differ from the surgeon")
    surgeon = require_active_veterinarian(store, surgeon_id)
    anaesthetist = get_staff(store, anaesthetist_id)
    if anaesthetist["role"] not in ("veterinarian", "nurse"):
        raise ValidationError(
            f"staff member {anaesthetist_id} is a {anaesthetist['role']};"
            " the anaesthetist must be a veterinarian or nurse"
        )
    if not anaesthetist["active"]:
        raise InvalidStateError(f"anaesthetist {anaesthetist_id} is inactive")
    branch_id = int(theatre["branch_id"])
    for member, label in ((surgeon, "surgeon"), (anaesthetist, "anaesthetist")):
        if not require_rota_coverage(
            store,
            staff_id=int(member["id"]),
            branch_id=branch_id,
            start=start,
            end=end,
            role=str(member["role"]),
        ):
            require_same_branch(member, theatre, role_label=label, context=_TEAM_CONTEXT)


def refuse_case_conflicts(
    store: Store, case: dict[str, Any], start: Any, end: Any, *, exclude: int | None
) -> None:
    refuse_resource_conflicts(
        store,
        animal_id=int(case["animal_id"]),
        room_id=int(case["theatre_room_id"]),
        room_label="theatre",
        staff=(
            (int(case["surgeon_id"]), "surgeon"),
            (int(case["anaesthetist_id"]), "anaesthetist"),
        ),
        start=start,
        end=end,
        exclude_surgery_case_id=exclude,
    )


def schedule_case(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    procedure_code: str,
    surgeon_id: int,
    anaesthetist_id: int,
    theatre_room_id: int,
    starts_at: str,
    duration_minutes: int | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    start = parse_instant(starts_at, field="starts at")
    with store.transaction():
        get_animal(store, animal_id)
        procedure = get_procedure(store, procedure_code)
        if not procedure["active"]:
            raise InvalidStateError(f"procedure {procedure['code']} is inactive")
        minutes = duration_minutes or int(procedure["typical_duration_minutes"])
        if not MIN_MINUTES <= minutes <= MAX_MINUTES:
            raise ValidationError(
                f"duration must be between {MIN_MINUTES} and {MAX_MINUTES} minutes"
            )
        end = start + timedelta(minutes=minutes)
        theatre = get_room(store, theatre_room_id)
        if theatre["kind"] != "surgery":
            raise ValidationError(
                f"room {theatre['name']} is a {theatre['kind']} room;"
                " surgery needs a surgery theatre"
            )
        resolve_branch(store, int(theatre["branch_id"]), require_active=True)
        require_surgery_team(
            store,
            surgeon_id=surgeon_id,
            anaesthetist_id=anaesthetist_id,
            theatre=theatre,
            start=start,
            end=end,
        )
        refuse_case_conflicts(
            store,
            {
                "animal_id": animal_id,
                "theatre_room_id": theatre_room_id,
                "surgeon_id": surgeon_id,
                "anaesthetist_id": anaesthetist_id,
            },
            start,
            end,
            exclude=None,
        )
        cursor = store.connection.execute(
            "INSERT INTO surgery_cases (animal_id, procedure_id, surgeon_id,"
            " anaesthetist_id, theatre_room_id, starts_at, ends_at, created_by,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                animal_id,
                procedure["id"],
                surgeon_id,
                anaesthetist_id,
                theatre_room_id,
                format_instant(start),
                format_instant(end),
                actor,
                now_iso(),
            ),
        )
        case_id = int(cursor.lastrowid or 0)
        store.audit(actor, "schedule", "surgery_case", case_id, str(procedure["code"]), now_iso())
    return get_case(store, case_id)


def update_checklist(
    store: Store,
    *,
    actor: str,
    case_id: int,
    fasting_confirmed: bool | None = None,
    consent_signed: bool | None = None,
    bloodwork_done: bool | None = None,
    weight_grams: int | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    if weight_grams is not None and weight_grams <= 0:
        raise ValidationError("weight must be a positive number of grams")
    if all(
        value is None for value in (fasting_confirmed, consent_signed, bloodwork_done, weight_grams)
    ):
        raise ValidationError("give at least one checklist item to record")
    with store.transaction():
        case = get_case(store, case_id)
        if case["status"] not in ("scheduled", "admitted"):
            raise InvalidStateError(
                f"surgery case {case_id} is {case['status']};"
                " the checklist closes once anaesthesia starts"
            )
        store.connection.execute(
            "UPDATE surgery_cases SET"
            " fasting_confirmed = COALESCE(?, fasting_confirmed),"
            " consent_signed = COALESCE(?, consent_signed),"
            " bloodwork_done = COALESCE(?, bloodwork_done),"
            " weight_grams = COALESCE(?, weight_grams) WHERE id = ?",
            (
                None if fasting_confirmed is None else int(fasting_confirmed),
                None if consent_signed is None else int(consent_signed),
                None if bloodwork_done is None else int(bloodwork_done),
                weight_grams,
                case_id,
            ),
        )
        store.audit(actor, "checklist", "surgery_case", case_id, "", now_iso())
    return get_case(store, case_id)
