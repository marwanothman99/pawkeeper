"""Admission lifecycle: stable/critical moves and terminal exits.

An open admission moves ``admitted -> stable <-> critical`` (never
back to ``admitted``: that was arrival, not a condition). Discharge
is the planned exit and requires the written summary plus no active
fluid orders, so volume accounting is closed before the animal
leaves; transfer and death are the unplanned exits and require
their reason. All three are final and stamp ``discharged_at``, the
end of the half-open stay interval. The deceased exit also creates
the general death record (manner ``inpatient``, linked to the
admission) in the same transaction - or links to the death already
recorded for the animal, when one exists - so an inpatient death
marks the animal deceased everywhere, exactly as euthanasia does.
"""

from __future__ import annotations

from vetora.common import (
    apply_transition,
    audit_now,
    audit_status,
    fetch_result,
    insert_or_conflict,
    now_iso,
)
from vetora.death import insert_death_record
from vetora.errors import InvalidStateError, ValidationError
from vetora.hospital import get_admission, require_open_admission
from vetora.registry import get_animal, require_active_veterinarian
from vetora.results_hospital import Admission, DischargeSummary, summary_from_row
from vetora.store import Store
from vetora.validation import (
    instant_or_now,
    optional_text,
    parse_date,
    parse_instant,
    require_actor,
    require_choice,
    require_positive_id,
    require_text,
)

TRANSITIONS: dict[str, tuple[str, ...]] = {
    "admitted": ("stable", "critical"),
    "stable": ("critical",),
    "critical": ("stable",),
    "discharged": (),
    "transferred": (),
    "deceased": (),
}
SUMMARY_SELECT = (
    "SELECT d.id, d.admission_id, d.summary, d.medications, d.follow_up_on,"
    " d.discharged_by, s.full_name AS discharged_by_name, d.created_by,"
    " d.created_at FROM discharge_summaries d"
    " JOIN staff s ON s.id = d.discharged_by"
)


def _exit_stamp(admission: Admission, at: str | None, *, field: str = "at") -> str:
    stamp = instant_or_now(at, field=field)
    if stamp > now_iso():
        raise ValidationError(f"{field} must not be in the future")
    if stamp < admission["admitted_at"]:
        raise ValidationError(f"{field} must not be before admission")
    return stamp


def _close_admission(
    store: Store,
    *,
    actor: str,
    admission: Admission,
    new_status: str,
    update_sql: str,
    update_params: tuple[object, ...],
) -> None:
    """Write a terminal exit and its status audit entry, in one place."""
    store.connection.execute(update_sql, update_params)
    audit_status(store, actor, "admission", int(admission["id"]), admission["status"], new_status)


def change_admission_status(
    store: Store, *, actor: str, admission_id: int, new_status: str
) -> Admission:
    """Mark an inpatient stable or critical; exits have their own verbs."""
    actor = require_actor(actor)
    require_choice(new_status, ("stable", "critical"), field="status", include_value=False)
    with store.transaction():
        admission = get_admission(store, admission_id)
        apply_transition(
            store,
            actor=actor,
            entity="admission",
            record_id=admission_id,
            label=f"admission {admission_id}",
            current=admission["status"],
            transitions=TRANSITIONS,
            new_status=new_status,
            update_sql="UPDATE admissions SET status = ? WHERE id = ?",
            update_params=(new_status, admission_id),
        )
    return get_admission(store, admission_id)


def discharge_admission(
    store: Store,
    *,
    actor: str,
    admission_id: int,
    summary: str,
    discharged_by: int,
    medications: str | None = None,
    follow_up_on: str | None = None,
    at: str | None = None,
) -> Admission:
    actor = require_actor(actor)
    clean_summary = require_text(summary, field="summary", max_length=2000)
    clean_medications = optional_text(medications, field="medications", max_length=1000)
    follow_up = parse_date(follow_up_on, field="follow up on") if follow_up_on else None
    with store.transaction():
        admission = require_open_admission(store, admission_id)
        stamp = _exit_stamp(admission, at)
        if follow_up is not None and follow_up < parse_instant(stamp, field="at").date():
            raise ValidationError("follow up on must not be before discharge")
        require_active_veterinarian(store, discharged_by)
        active_fluids = store.connection.execute(
            "SELECT COUNT(*) FROM fluid_orders WHERE admission_id = ? AND status = 'active'",
            (admission_id,),
        ).fetchone()[0]
        if int(active_fluids):
            raise InvalidStateError(
                f"admission {admission_id} has {active_fluids} active fluid"
                " order(s); stop or complete them before discharge"
            )
        summary_id = insert_or_conflict(
            store,
            "INSERT INTO discharge_summaries (admission_id, summary, medications,"
            " follow_up_on, discharged_by, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                admission_id,
                clean_summary,
                clean_medications,
                follow_up.isoformat() if follow_up else None,
                discharged_by,
                actor,
                now_iso(),
            ),
            conflict=f"admission {admission_id} already has a discharge summary",
        )
        audit_now(store, actor, "create", "discharge_summary", summary_id, clean_summary[:80])
        _close_admission(
            store,
            actor=actor,
            admission=admission,
            new_status="discharged",
            update_sql="UPDATE admissions SET status = 'discharged', discharged_at = ?"
            " WHERE id = ?",
            update_params=(stamp, admission_id),
        )
    return get_admission(store, admission_id)


def end_admission(
    store: Store,
    *,
    actor: str,
    admission_id: int,
    new_status: str,
    reason: str,
    at: str | None = None,
) -> Admission:
    """Transfer or death: the unplanned terminal exits, reason required."""
    actor = require_actor(actor)
    require_choice(new_status, ("transferred", "deceased"), field="status", include_value=False)
    clean_reason = require_text(reason, field="reason", max_length=500)
    with store.transaction():
        admission = require_open_admission(store, admission_id)
        stamp = _exit_stamp(admission, at)
        _close_admission(
            store,
            actor=actor,
            admission=admission,
            new_status=new_status,
            update_sql="UPDATE admissions SET status = ?, discharged_at = ?,"
            " outcome_reason = ? WHERE id = ?",
            update_params=(new_status, stamp, clean_reason, admission_id),
        )
        if new_status == "deceased":
            existing = store.connection.execute(
                "SELECT id FROM death_records WHERE animal_id = ?",
                (admission["animal_id"],),
            ).fetchone()
            if existing is None:
                insert_death_record(
                    store,
                    actor=actor,
                    animal_id=admission["animal_id"],
                    owner_id=get_animal(store, admission["animal_id"])["owner_id"],
                    branch_id=admission["branch_id"],
                    manner="inpatient",
                    died_at=stamp,
                    recorded_by=admission["attending_vet_id"],
                    cause=clean_reason,
                    admission_id=admission_id,
                )
        audit_now(store, actor, new_status, "admission", admission_id, clean_reason)
    return get_admission(store, admission_id)


def get_discharge_summary(store: Store, *, admission_id: int) -> DischargeSummary:
    require_positive_id(admission_id, field="admission id")
    get_admission(store, admission_id)
    return fetch_result(
        store,
        SUMMARY_SELECT + " WHERE d.admission_id = ?",
        (admission_id,),
        missing=f"admission {admission_id} has no discharge summary",
        convert=summary_from_row,
    )
