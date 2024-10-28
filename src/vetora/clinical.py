"""Clinical records: visits, diagnoses, treatments and vaccinations.

A visit is the clinical encounter for one animal with one veterinarian,
optionally tied to the appointment that brought them in. Diagnoses and
treatments belong to a visit and cannot be added once it is closed;
closing refuses while treatments are still planned, so a closed record
never silently drops intended care. Vaccinations carry an explicit due
date derived from the booster interval, which drives due-list reporting.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Literal, overload

from vetora.common import audit_now, fetch_result, fetch_results, insert_or_conflict, now_iso
from vetora.errors import InvalidStateError, ValidationError
from vetora.registry import get_animal, get_staff
from vetora.results import (
    Diagnosis,
    Treatment,
    Visit,
    VisitRecord,
    diagnosis_from_row,
    treatment_from_row,
    visit_from_row,
)
from vetora.scheduling import get_appointment
from vetora.store import Store
from vetora.validation import (
    format_instant,
    optional_text,
    parse_instant,
    require_actor,
    require_choice,
    require_limit,
    require_positive_id,
    require_text,
)

SEVERITIES = ("mild", "moderate", "severe", "critical")
DIAGNOSIS_STATUSES = ("active", "resolved", "ruled_out")
TREATMENT_KINDS = ("procedure", "medication", "surgery", "imaging", "laboratory", "other")
TREATMENT_STATUSES = ("planned", "done", "cancelled")

_VISIT_SELECT = (
    "SELECT v.id, v.animal_id, a.name AS animal_name, a.owner_id,"
    " v.veterinarian_id, s.full_name AS veterinarian_name, v.appointment_id,"
    " v.started_at, v.ended_at, v.status, v.presenting_complaint, v.notes,"
    " v.weight_grams, v.created_at FROM visits v"
    " JOIN animals a ON a.id = v.animal_id JOIN staff s ON s.id = v.veterinarian_id"
)


def open_visit(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    veterinarian_id: int,
    started_at: str,
    presenting_complaint: str,
    appointment_id: int | None = None,
    notes: str | None = None,
    weight_grams: int | None = None,
) -> Visit:
    actor = require_actor(actor)
    complaint = require_text(presenting_complaint, field="presenting complaint", max_length=500)
    clean_notes = optional_text(notes, field="notes", max_length=2000)
    start = parse_instant(started_at, field="started at")
    if weight_grams is not None and weight_grams <= 0:
        raise ValidationError("weight must be a positive number of grams")
    with store.transaction():
        get_animal(store, animal_id)
        veterinarian = get_staff(store, veterinarian_id)
        if veterinarian["role"] != "veterinarian":
            raise ValidationError(f"staff member {veterinarian_id} is not a veterinarian")
        if appointment_id is not None:
            appointment = get_appointment(store, appointment_id)
            if appointment["animal_id"] != animal_id:
                raise ValidationError("appointment is for a different animal")
            if appointment["veterinarian_id"] != veterinarian_id:
                raise ValidationError("appointment is with a different veterinarian")
            if appointment["status"] not in ("checked_in", "completed"):
                raise InvalidStateError(
                    f"appointment {appointment_id} is {appointment['status']};"
                    " check it in before opening a visit"
                )
        visit_id = insert_or_conflict(
            store,
            "INSERT INTO visits (animal_id, veterinarian_id, appointment_id, started_at,"
            " presenting_complaint, notes, weight_grams, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                animal_id,
                veterinarian_id,
                appointment_id,
                format_instant(start),
                complaint,
                clean_notes,
                weight_grams,
                now_iso(),
            ),
            conflict=f"appointment {appointment_id} already has a visit",
        )
        audit_now(store, actor, "open", "visit", visit_id, complaint)
    return get_visit(store, visit_id)


def get_visit(store: Store, visit_id: int) -> Visit:
    require_positive_id(visit_id, field="visit id")
    return fetch_result(
        store,
        _VISIT_SELECT + " WHERE v.id = ?",
        (visit_id,),
        missing=f"visit {visit_id} does not exist",
        convert=visit_from_row,
    )


def list_visits(
    store: Store, *, animal_id: int | None = None, status: str | None = None, limit: int = 100
) -> list[Visit]:
    if status is not None:
        require_choice(status, ("open", "closed"), field="status")
    require_limit(limit)
    return fetch_results(
        store,
        _VISIT_SELECT + " WHERE (? IS NULL OR v.animal_id = ?)"
        " AND (? IS NULL OR v.status = ?) ORDER BY v.started_at DESC, v.id DESC LIMIT ?",
        (animal_id, animal_id, status, status, limit),
        convert=visit_from_row,
    )


def _require_open_visit(store: Store, visit_id: int) -> Visit:
    visit = get_visit(store, visit_id)
    if visit["status"] != "open":
        raise InvalidStateError(f"visit {visit_id} is closed and cannot be changed")
    return visit


def close_visit(
    store: Store, *, actor: str, visit_id: int, ended_at: str, notes: str | None = None
) -> Visit:
    actor = require_actor(actor)
    end = parse_instant(ended_at, field="ended at")
    clean_notes = optional_text(notes, field="notes", max_length=2000)
    with store.transaction():
        visit = _require_open_visit(store, visit_id)
        if format_instant(end) < visit["started_at"]:
            raise ValidationError("ended at must not be before the visit started")
        planned = store.connection.execute(
            "SELECT COUNT(*) FROM treatments WHERE visit_id = ? AND status = 'planned'",
            (visit_id,),
        ).fetchone()[0]
        if planned:
            raise InvalidStateError(
                f"visit {visit_id} still has {planned} planned treatment(s);"
                " complete or cancel them before closing"
            )
        store.connection.execute(
            "UPDATE visits SET status = 'closed', ended_at = ?,"
            " notes = COALESCE(?, notes) WHERE id = ?",
            (format_instant(end), clean_notes, visit_id),
        )
        audit_now(store, actor, "close", "visit", visit_id, "")
    return get_visit(store, visit_id)


def add_diagnosis(
    store: Store,
    *,
    actor: str,
    visit_id: int,
    code: str,
    description: str,
    severity: str = "moderate",
) -> Diagnosis:
    actor = require_actor(actor)
    clean_code = require_text(code, field="diagnosis code", max_length=32).upper()
    clean_description = require_text(description, field="description", max_length=500)
    require_choice(severity, SEVERITIES, field="severity")
    with store.transaction():
        _require_open_visit(store, visit_id)
        diagnosis_id = insert_or_conflict(
            store,
            "INSERT INTO diagnoses (visit_id, code, description, severity, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (visit_id, clean_code, clean_description, severity, now_iso()),
            conflict=f"visit {visit_id} already has diagnosis {clean_code}",
        )
        audit_now(store, actor, "diagnose", "visit", visit_id, clean_code)
    return _get_child(store, "diagnoses", diagnosis_id)


def set_diagnosis_status(store: Store, *, actor: str, diagnosis_id: int, status: str) -> Diagnosis:
    actor = require_actor(actor)
    require_choice(status, DIAGNOSIS_STATUSES, field="status")
    with store.transaction():
        diagnosis = _get_child(store, "diagnoses", diagnosis_id)
        _require_open_visit(store, diagnosis["visit_id"])
        store.connection.execute(
            "UPDATE diagnoses SET status = ? WHERE id = ?", (status, diagnosis_id)
        )
        audit_now(store, actor, "diagnosis_status", "visit", diagnosis["visit_id"], status)
    return _get_child(store, "diagnoses", diagnosis_id)


def add_treatment(
    store: Store,
    *,
    actor: str,
    visit_id: int,
    kind: str,
    description: str,
    quantity: int = 1,
    price_code: str | None = None,
    recorded_at: str | None = None,
) -> Treatment:
    actor = require_actor(actor)
    require_choice(kind, TREATMENT_KINDS, field="treatment kind")
    # Bundle import replays the original authoredOn so a re-export is
    # semantically identical; interactive use stamps now.
    stamp = (
        format_instant(parse_instant(recorded_at, field="recorded at"))
        if recorded_at
        else now_iso()
    )
    clean_description = require_text(description, field="description", max_length=500)
    clean_price_code = optional_text(price_code, field="price code", max_length=64)
    if quantity <= 0:
        raise ValidationError("quantity must be positive")
    with store.transaction():
        _require_open_visit(store, visit_id)
        cursor = store.connection.execute(
            "INSERT INTO treatments (visit_id, kind, description, price_code, quantity,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (visit_id, kind, clean_description, clean_price_code, quantity, stamp),
        )
        treatment_id = int(cursor.lastrowid or 0)
        audit_now(store, actor, "treat", "visit", visit_id, clean_description)
    return _get_child(store, "treatments", treatment_id)


def set_treatment_status(
    store: Store,
    *,
    actor: str,
    treatment_id: int,
    status: str,
    performed_by: int | None = None,
    performed_at: str | None = None,
) -> Treatment:
    actor = require_actor(actor)
    require_choice(status, TREATMENT_STATUSES, field="status")
    with store.transaction():
        treatment = _get_child(store, "treatments", treatment_id)
        _require_open_visit(store, treatment["visit_id"])
        if treatment["status"] != "planned":
            raise InvalidStateError(
                f"treatment {treatment_id} is {treatment['status']} and is final"
            )
        stamp = None
        if status == "done":
            if performed_by is None:
                raise ValidationError("performed by is required when a treatment is done")
            get_staff(store, performed_by)
            stamp = format_instant(
                parse_instant(performed_at, field="performed at")
                if performed_at
                else parse_instant(now_iso(), field="performed at")
            )
        store.connection.execute(
            "UPDATE treatments SET status = ?, performed_by = ?, performed_at = ? WHERE id = ?",
            (status, performed_by if status == "done" else None, stamp, treatment_id),
        )
        audit_now(store, actor, "treatment_status", "visit", treatment["visit_id"], status)
    return _get_child(store, "treatments", treatment_id)


def visit_record(store: Store, visit_id: int) -> VisitRecord:
    """The full record: visit plus its diagnoses and treatments, set-based."""
    return {
        "visit": get_visit(store, visit_id),
        "diagnoses": fetch_results(
            store,
            "SELECT id, visit_id, code, description, severity, status, created_at"
            " FROM diagnoses WHERE visit_id = ? ORDER BY id",
            (visit_id,),
            convert=diagnosis_from_row,
        ),
        "treatments": fetch_results(
            store,
            "SELECT id, visit_id, kind, description, price_code, quantity, status,"
            " performed_by, performed_at, created_at FROM treatments"
            " WHERE visit_id = ? ORDER BY id",
            (visit_id,),
            convert=treatment_from_row,
        ),
    }


_CHILD_TABLES: dict[str, tuple[str, Callable[[sqlite3.Row], Diagnosis | Treatment]]] = {
    "diagnoses": (
        "SELECT id, visit_id, code, description, severity, status, created_at"
        " FROM diagnoses WHERE id = ?",
        diagnosis_from_row,
    ),
    "treatments": (
        "SELECT id, visit_id, kind, description, price_code, quantity, status,"
        " performed_by, performed_at, created_at FROM treatments WHERE id = ?",
        treatment_from_row,
    ),
}


@overload
def _get_child(store: Store, table: Literal["diagnoses"], row_id: int) -> Diagnosis: ...


@overload
def _get_child(store: Store, table: Literal["treatments"], row_id: int) -> Treatment: ...


def _get_child(store: Store, table: str, row_id: int) -> Diagnosis | Treatment:
    require_positive_id(row_id, field="id")
    sql, convert = _CHILD_TABLES[table]
    return fetch_result(
        store, sql, (row_id,), missing=f"{table[:-1]} {row_id} does not exist", convert=convert
    )
