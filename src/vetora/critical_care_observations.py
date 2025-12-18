"""Critical-care observations: the charted vitals timeline.

An observation is recorded only while its chart is active, inside
the chart window and never in the future, by an active staff member.
At least one clinical field must be charted - a note alone is not an
observation - vitals share the shared physiological bounds, and
blood pressure is recorded as a pair with systolic above diastolic.
A chart whose admission has left the ward, or whose animal is
deceased, refuses new observations until it is closed.
"""

from __future__ import annotations

from vetora.common import audit_now, fetch_limited, insert_row, now_iso, result_getter
from vetora.critical_care import admission_row, get_chart
from vetora.errors import InvalidStateError, ValidationError
from vetora.registry import require_active_staff, require_living_animal
from vetora.results_triage import MonitoringObservation, observation_from_row
from vetora.store import Store
from vetora.validation import (
    MENTATIONS,
    instant_or_now,
    optional_text,
    parse_temperature_tenths,
    require_actor,
    require_blood_pressure,
    require_choice,
    require_vitals,
)

OBSERVATION_SELECT = (
    "SELECT m.id, m.chart_id, m.observed_at, m.observer_id,"
    " s.full_name AS observer_name, m.heart_rate, m.respiratory_rate,"
    " m.temperature_tenths, m.spo2_percent, m.systolic_bp,"
    " m.diastolic_bp, m.pain_score, m.mentation, m.notes,"
    " m.created_by, m.created_at FROM monitoring_observations m"
    " JOIN staff s ON s.id = m.observer_id"
)


def record_observation(
    store: Store,
    *,
    actor: str,
    chart_id: int,
    observer_id: int,
    observed_at: str | None = None,
    heart_rate: int | None = None,
    respiratory_rate: int | None = None,
    temperature_c: str | None = None,
    spo2_percent: int | None = None,
    systolic_bp: int | None = None,
    diastolic_bp: int | None = None,
    pain_score: int | None = None,
    mentation: str | None = None,
    notes: str | None = None,
) -> MonitoringObservation:
    actor = require_actor(actor)
    require_choice(mentation, MENTATIONS, field="mentation")
    require_vitals(
        {
            "heart_rate": heart_rate,
            "respiratory_rate": respiratory_rate,
            "spo2_percent": spo2_percent,
            "systolic_bp": systolic_bp,
            "diastolic_bp": diastolic_bp,
            "pain_score": pain_score,
        }
    )
    require_blood_pressure(systolic_bp, diastolic_bp, pair=True)
    tenths = parse_temperature_tenths(temperature_c) if temperature_c is not None else None
    clinical = (
        heart_rate,
        respiratory_rate,
        tenths,
        spo2_percent,
        systolic_bp,
        pain_score,
        mentation,
    )
    if all(value is None for value in clinical):
        raise ValidationError("record at least one observation")
    clean_notes = optional_text(notes, field="notes", max_length=1000)
    stamp = instant_or_now(observed_at, field="observed at")
    if stamp > now_iso():
        raise ValidationError("observed at must not be in the future")
    with store.transaction():
        chart = get_chart(store, chart_id)
        if chart["status"] != "active":
            raise InvalidStateError(
                f"monitoring chart {chart_id} is closed; observations"
                " are recorded only while a chart is active"
            )
        if stamp < chart["started_at"]:
            raise ValidationError("observed at must not be before the chart started")
        require_living_animal(store, chart["animal_id"], what="monitoring observation")
        if chart["admission_id"] is not None:
            admission = admission_row(store, chart["admission_id"])
            if admission["status"] not in ("admitted", "stable", "critical"):
                raise InvalidStateError(
                    f"admission {chart['admission_id']} is {admission['status']};"
                    " close the monitoring chart instead of charting on it"
                )
        require_active_staff(store, observer_id)
        observation_id = insert_row(
            store,
            "INSERT INTO monitoring_observations (chart_id, observed_at,"
            " observer_id, heart_rate, respiratory_rate, temperature_tenths,"
            " spo2_percent, systolic_bp, diastolic_bp, pain_score, mentation,"
            " notes, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                chart_id,
                stamp,
                observer_id,
                heart_rate,
                respiratory_rate,
                tenths,
                spo2_percent,
                systolic_bp,
                diastolic_bp,
                pain_score,
                mentation,
                clean_notes,
                actor,
                now_iso(),
            ),
        )
        audit_now(store, actor, "observe", "monitoring_chart", chart_id, stamp)
    return get_observation(store, observation_id)


get_observation = result_getter(
    OBSERVATION_SELECT,
    "m",
    "monitoring observation",
    observation_from_row,
    id_field="observation id",
)


def list_observations(
    store: Store, *, chart_id: int, limit: int = 200
) -> list[MonitoringObservation]:
    get_chart(store, chart_id)
    return fetch_limited(
        store,
        OBSERVATION_SELECT + " WHERE m.chart_id = ? ORDER BY m.observed_at, m.id",
        (chart_id,),
        observation_from_row,
        limit,
    )
