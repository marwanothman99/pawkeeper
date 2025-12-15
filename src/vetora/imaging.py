"""Diagnostic imaging studies: request, schedule, perform, cancel.

A study moves requested -> scheduled -> performed -> reported ->
closed, or is cancelled (with a reason) before it is performed; an
urgent study may be performed straight from requested. Reports and
critical communication live in ``vetora.imaging_reports``; a new
request refuses a deceased animal. Turnaround, overdue and summary
reporting live in ``vetora.imaging_reporting``.
"""

from __future__ import annotations

from vetora.branches import branch_filter_id, resolve_branch
from vetora.clinical import get_visit
from vetora.common import (
    audit_now,
    fetch_limited,
    insert_or_conflict,
    now_iso,
    require_same_animal,
    require_transition,
    result_getter,
)
from vetora.errors import ValidationError
from vetora.money import parse_optional_fee_cents
from vetora.registry import get_animal, require_active_staff, require_living_animal
from vetora.results_imaging import ImagingStudy, study_from_row
from vetora.store import Store
from vetora.validation import (
    format_instant,
    instant_or_now,
    optional_text,
    parse_instant,
    require_actor,
    require_choice,
    require_text,
)

MODALITIES = ("radiography", "ultrasound", "ct", "mri", "endoscopy")
BODY_REGIONS = (
    "abdomen",
    "thorax",
    "head",
    "neck",
    "spine",
    "pelvis",
    "forelimb",
    "hindlimb",
    "whole_body",
    "other",
)
PRIORITIES = ("routine", "urgent")
STATUSES = ("requested", "scheduled", "performed", "reported", "closed", "cancelled")
SEDATION_TYPES = ("none", "sedation", "general_anaesthesia")
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "requested": ("scheduled", "performed", "cancelled"),
    "scheduled": ("scheduled", "performed", "cancelled"),
    "performed": ("reported",),
    "reported": ("closed",),
    "closed": (),
    "cancelled": (),
}

STUDY_SELECT = (
    "SELECT s.id, s.animal_id, a.name AS animal_name, a.species,"
    " a.owner_id, o.full_name AS owner_name, o.email AS owner_email,"
    " s.branch_id, b.code AS branch_code, s.visit_id, s.modality,"
    " s.body_region, s.indication, s.priority, s.status, s.requested_by,"
    " rq.full_name AS requested_by_name, s.requested_at, s.scheduled_at,"
    " s.performed_by, pf.full_name AS performed_by_name, s.performed_at,"
    " s.sedation_type, s.sedation_notes, s.external_referral,"
    " s.external_provider, s.fee_cents, s.cancel_reason, s.cancelled_at,"
    " s.notes, s.created_by, s.created_at, r.id AS report_id,"
    " r.reported_at, COALESCE(r.critical, 0) AS critical,"
    " (r.critical_communicated_at IS NOT NULL) AS critical_communicated,"
    " (SELECT COUNT(*) FROM imaging_measurements m WHERE m.study_id = s.id)"
    " AS measurement_count"
    " FROM imaging_studies s JOIN animals a ON a.id = s.animal_id"
    " JOIN owners o ON o.id = a.owner_id JOIN branches b ON b.id = s.branch_id"
    " JOIN staff rq ON rq.id = s.requested_by"
    " LEFT JOIN staff pf ON pf.id = s.performed_by"
    " LEFT JOIN imaging_reports r ON r.study_id = s.id"
)


def request_study(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    modality: str,
    body_region: str,
    indication: str,
    requested_by: int,
    branch: str | int | None = None,
    visit_id: int | None = None,
    priority: str = "routine",
    requested_at: str | None = None,
    sedation_type: str = "none",
    sedation_notes: str | None = None,
    external_referral: bool = False,
    external_provider: str | None = None,
    fee: str | None = None,
    notes: str | None = None,
) -> ImagingStudy:
    actor = require_actor(actor)
    require_choice(modality, MODALITIES, field="modality")
    require_choice(body_region, BODY_REGIONS, field="body region")
    require_choice(priority, PRIORITIES, field="priority")
    require_choice(sedation_type, SEDATION_TYPES, field="sedation type")
    clean_indication = require_text(indication, field="indication", max_length=500)
    clean_sedation = optional_text(sedation_notes, field="sedation notes", max_length=500)
    if (sedation_type != "none") != (clean_sedation is not None):
        raise ValidationError(
            "sedation notes (the anaesthesia link) are required exactly when"
            " the animal is sedated or anaesthetised"
        )
    clean_provider = optional_text(external_provider, field="external provider", max_length=200)
    if external_referral != (clean_provider is not None):
        raise ValidationError(
            "an external provider is named exactly when the study is referred out"
        )
    fee_cents = parse_optional_fee_cents(fee, field="fee")
    clean_notes = optional_text(notes, field="notes", max_length=1000)
    stamp = instant_or_now(requested_at, field="requested at")
    with store.transaction():
        get_animal(store, animal_id)
        require_living_animal(store, animal_id, what="imaging study")
        requester = require_active_staff(store, requested_by)
        if visit_id is not None:
            require_same_animal(get_visit(store, visit_id), animal_id, label="visit")
        site = resolve_branch(
            store, branch if branch is not None else requester["branch_id"], require_active=True
        )
        study_id = insert_or_conflict(
            store,
            "INSERT INTO imaging_studies (animal_id, branch_id, visit_id, modality,"
            " body_region, indication, priority, status, requested_by, requested_at,"
            " sedation_type, sedation_notes, external_referral, external_provider,"
            " fee_cents, notes, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'requested', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                animal_id,
                site["id"],
                visit_id,
                modality,
                body_region,
                clean_indication,
                priority,
                requested_by,
                stamp,
                sedation_type,
                clean_sedation,
                1 if external_referral else 0,
                clean_provider,
                fee_cents,
                clean_notes,
                actor,
                now_iso(),
            ),
            conflict="imaging study conflicts with an existing record",
        )
        audit_now(store, actor, "request", "imaging_study", study_id, modality)
    return get_study(store, study_id)


get_study = result_getter(STUDY_SELECT, "s", "imaging study", study_from_row, id_field="study id")


def list_studies(
    store: Store,
    *,
    animal_id: int | None = None,
    branch: str | int | None = None,
    modality: str | None = None,
    status: str | None = None,
    priority: str | None = None,
    limit: int = 200,
) -> list[ImagingStudy]:
    require_choice(modality, MODALITIES, field="modality")
    require_choice(status, STATUSES, field="status")
    require_choice(priority, PRIORITIES, field="priority")
    if animal_id is not None:
        get_animal(store, animal_id)
    branch_id = branch_filter_id(store, branch)
    return fetch_limited(
        store,
        STUDY_SELECT + " WHERE (:animal IS NULL OR s.animal_id = :animal)"
        " AND (:branch IS NULL OR s.branch_id = :branch)"
        " AND (:modality IS NULL OR s.modality = :modality)"
        " AND (:status IS NULL OR s.status = :status)"
        " AND (:priority IS NULL OR s.priority = :priority)"
        " ORDER BY CASE s.priority WHEN 'urgent' THEN 0 ELSE 1 END,"
        " s.requested_at, s.id",
        {
            "animal": animal_id,
            "branch": branch_id,
            "modality": modality,
            "status": status,
            "priority": priority,
        },
        study_from_row,
        limit,
    )


def require_study_transition(store: Store, study_id: int, new_status: str) -> ImagingStudy:
    study = get_study(store, study_id)
    require_transition(TRANSITIONS, f"imaging study {study_id}", study["status"], new_status)
    return study


def apply_study_update(
    store: Store,
    *,
    actor: str,
    study_id: int,
    action: str,
    detail: str,
    sql: str,
    params: tuple[object, ...],
) -> ImagingStudy:
    """Write one study update, audit it, and return the fresh study.

    The execute/audit/refetch tail every lifecycle step shares, inside
    the caller's transaction; ``sql`` is a closed literal from the
    caller, never input.
    """
    store.connection.execute(sql, params)
    audit_now(store, actor, action, "imaging_study", study_id, detail)
    return get_study(store, study_id)


def stamp_not_before(value: str | None, *, field: str, floor: str, floor_label: str) -> str:
    stamp = instant_or_now(value, field=field)
    if stamp < floor:
        raise ValidationError(f"{field} must not be before {floor_label}")
    return stamp


def schedule_study(store: Store, *, actor: str, study_id: int, scheduled_at: str) -> ImagingStudy:
    actor = require_actor(actor)
    stamp = format_instant(parse_instant(scheduled_at, field="scheduled at"))
    with store.transaction():
        study = require_study_transition(store, study_id, "scheduled")
        if stamp < study["requested_at"]:
            raise ValidationError("scheduled at must not be before the request")
        return apply_study_update(
            store,
            actor=actor,
            study_id=study_id,
            action="schedule",
            detail=stamp,
            sql="UPDATE imaging_studies SET status = 'scheduled', scheduled_at = ? WHERE id = ?",
            params=(stamp, study_id),
        )


def perform_study(
    store: Store,
    *,
    actor: str,
    study_id: int,
    performed_by: int,
    performed_at: str | None = None,
) -> ImagingStudy:
    actor = require_actor(actor)
    with store.transaction():
        study = require_study_transition(store, study_id, "performed")
        require_active_staff(store, performed_by)
        stamp = stamp_not_before(
            performed_at,
            field="performed at",
            floor=study["requested_at"],
            floor_label="the request",
        )
        return apply_study_update(
            store,
            actor=actor,
            study_id=study_id,
            action="perform",
            detail=study["modality"],
            sql="UPDATE imaging_studies SET status = 'performed', performed_by = ?,"
            " performed_at = ? WHERE id = ?",
            params=(performed_by, stamp, study_id),
        )


def cancel_study(
    store: Store,
    *,
    actor: str,
    study_id: int,
    reason: str,
    cancelled_at: str | None = None,
) -> ImagingStudy:
    actor = require_actor(actor)
    clean_reason = require_text(reason, field="cancel reason", max_length=500)
    with store.transaction():
        study = require_study_transition(store, study_id, "cancelled")
        stamp = stamp_not_before(
            cancelled_at,
            field="cancelled at",
            floor=study["requested_at"],
            floor_label="the request",
        )
        return apply_study_update(
            store,
            actor=actor,
            study_id=study_id,
            action="cancel",
            detail=clean_reason,
            sql="UPDATE imaging_studies SET status = 'cancelled', cancel_reason = ?,"
            " cancelled_at = ? WHERE id = ?",
            params=(clean_reason, stamp, study_id),
        )
