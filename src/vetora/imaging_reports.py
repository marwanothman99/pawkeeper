"""Imaging reports, critical communication, measurements, closing.

The report is one row per study, written by a veterinarian only
after the study was performed; a critical report must carry a
communication record - who was told and when, never before the
report - before the study may close. Measurements hang off a
performed, unclosed study, one label at a time.
"""

from __future__ import annotations

import math

from vetora.common import (
    audit_now,
    fetch_result,
    fetch_results,
    insert_or_conflict,
    now_iso,
)
from vetora.errors import InvalidStateError, ValidationError
from vetora.imaging import (
    apply_study_update,
    get_study,
    require_study_transition,
    stamp_not_before,
)
from vetora.registry import require_active_staff, require_active_veterinarian
from vetora.results_imaging import (
    ImagingMeasurement,
    ImagingReport,
    ImagingStudy,
    ImagingStudyDetail,
    measurement_from_row,
    report_from_row,
)
from vetora.store import Store
from vetora.validation import optional_text, require_actor, require_text

_REPORT_SELECT = (
    "SELECT r.id, r.study_id, r.reporter_id, st.full_name AS reporter_name,"
    " r.reported_at, r.findings, r.impression, r.recommendation, r.critical,"
    " r.critical_communicated_to, r.critical_communicated_at,"
    " r.created_by, r.created_at FROM imaging_reports r"
    " JOIN staff st ON st.id = r.reporter_id"
)
_MEASUREMENT_SELECT = (
    "SELECT m.id, m.study_id, m.label, m.value, m.unit, m.recorded_by,"
    " st.full_name AS recorded_by_name, m.recorded_at, m.created_by,"
    " m.created_at FROM imaging_measurements m"
    " JOIN staff st ON st.id = m.recorded_by"
)


def _require_report(store: Store, study_id: int) -> ImagingReport:
    return fetch_result(
        store,
        _REPORT_SELECT + " WHERE r.study_id = ?",
        (study_id,),
        missing=f"imaging study {study_id} has no report",
        convert=report_from_row,
    )


def _get_report(store: Store, study_id: int) -> ImagingReport | None:
    row = store.connection.execute(_REPORT_SELECT + " WHERE r.study_id = ?", (study_id,)).fetchone()
    return report_from_row(row) if row is not None else None


def report_study(
    store: Store,
    *,
    actor: str,
    study_id: int,
    reporter_id: int,
    findings: str,
    impression: str,
    recommendation: str | None = None,
    critical: bool = False,
    reported_at: str | None = None,
) -> ImagingReport:
    actor = require_actor(actor)
    clean_findings = require_text(findings, field="findings", max_length=2000)
    clean_impression = require_text(impression, field="impression", max_length=2000)
    clean_recommendation = optional_text(recommendation, field="recommendation", max_length=1000)
    with store.transaction():
        study = require_study_transition(store, study_id, "reported")
        require_active_veterinarian(store, reporter_id)
        stamp = stamp_not_before(
            reported_at,
            field="reported at",
            floor=str(study["performed_at"]),
            floor_label="the study was performed",
        )
        insert_or_conflict(
            store,
            "INSERT INTO imaging_reports (study_id, reporter_id, reported_at, findings,"
            " impression, recommendation, critical, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                study_id,
                reporter_id,
                stamp,
                clean_findings,
                clean_impression,
                clean_recommendation,
                1 if critical else 0,
                actor,
                now_iso(),
            ),
            conflict=f"imaging study {study_id} already has a report",
        )
        store.connection.execute(
            "UPDATE imaging_studies SET status = 'reported' WHERE id = ?", (study_id,)
        )
        audit_now(store, actor, "report", "imaging_study", study_id, "critical" if critical else "")
    return _require_report(store, study_id)


def communicate_critical(
    store: Store,
    *,
    actor: str,
    study_id: int,
    communicated_to: str,
    communicated_at: str | None = None,
) -> ImagingReport:
    actor = require_actor(actor)
    clean_to = require_text(communicated_to, field="communicated to", max_length=200)
    with store.transaction():
        get_study(store, study_id)
        report = _get_report(store, study_id)
        if report is None:
            raise InvalidStateError(f"imaging study {study_id} has no report to communicate")
        if not report["critical"]:
            raise InvalidStateError(f"imaging study {study_id} report is not critical")
        if report["critical_communicated_at"] is not None:
            raise InvalidStateError(
                f"critical findings for imaging study {study_id} were already"
                f" communicated to {report['critical_communicated_to']}"
            )
        stamp = stamp_not_before(
            communicated_at,
            field="communicated at",
            floor=report["reported_at"],
            floor_label="the report",
        )
        store.connection.execute(
            "UPDATE imaging_reports SET critical_communicated_to = ?,"
            " critical_communicated_at = ? WHERE study_id = ?",
            (clean_to, stamp, study_id),
        )
        audit_now(store, actor, "communicate", "imaging_study", study_id, clean_to)
    return _require_report(store, study_id)


def close_study(store: Store, *, actor: str, study_id: int) -> ImagingStudy:
    actor = require_actor(actor)
    with store.transaction():
        study = require_study_transition(store, study_id, "closed")
        if study["critical"] and not study["critical_communicated"]:
            raise InvalidStateError(
                f"imaging study {study_id} has critical findings that have not"
                " been communicated; communicate them before closing"
            )
        return apply_study_update(
            store,
            actor=actor,
            study_id=study_id,
            action="close",
            detail="",
            sql="UPDATE imaging_studies SET status = 'closed' WHERE id = ?",
            params=(study_id,),
        )


def add_measurement(
    store: Store,
    *,
    actor: str,
    study_id: int,
    label: str,
    value: float,
    unit: str,
    recorded_by: int,
    recorded_at: str | None = None,
) -> ImagingMeasurement:
    actor = require_actor(actor)
    clean_label = require_text(label, field="label", max_length=120)
    clean_unit = require_text(unit, field="unit", max_length=32)
    if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
        raise ValidationError("measurement value must be a positive finite number")
    with store.transaction():
        study = get_study(store, study_id)
        if study["status"] not in ("performed", "reported"):
            raise InvalidStateError(
                f"imaging study {study_id} is {study['status']}; measurements"
                " belong to a performed, unclosed study"
            )
        require_active_staff(store, recorded_by)
        stamp = stamp_not_before(
            recorded_at,
            field="recorded at",
            floor=str(study["performed_at"]),
            floor_label="the study was performed",
        )
        measurement_id = insert_or_conflict(
            store,
            "INSERT INTO imaging_measurements (study_id, label, value, unit,"
            " recorded_by, recorded_at, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (study_id, clean_label, value, clean_unit, recorded_by, stamp, actor, now_iso()),
            conflict=f"measurement {clean_label} already exists on study {study_id}",
        )
        audit_now(store, actor, "measure", "imaging_study", study_id, clean_label)
    return fetch_result(
        store,
        _MEASUREMENT_SELECT + " WHERE m.id = ?",
        (measurement_id,),
        missing=f"imaging measurement {measurement_id} does not exist",
        convert=measurement_from_row,
    )


def study_detail(store: Store, study_id: int) -> ImagingStudyDetail:
    study = get_study(store, study_id)
    return {
        "study": study,
        "report": _get_report(store, study_id),
        "measurements": fetch_results(
            store,
            _MEASUREMENT_SELECT + " WHERE m.study_id = ? ORDER BY m.id",
            (study_id,),
            convert=measurement_from_row,
        ),
    }
