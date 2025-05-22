"""Observation charts: the ward round's vitals timeline.

A chart is recorded only while the admission is open, at an instant
inside the stay and never in the future, by an active staff member.
Vitals share the surgery timeline's physiological bounds (see
``validation.VITAL_RANGES``), temperature is stored as exact tenths,
pain is scored 0-10, and at least one clinical field must be
charted - a note alone is not an observation. The trend summarises
min/max/count/latest per metric in SQL through the shared
``metric_trend``.
"""

from __future__ import annotations

from typing import Any

from vetora.common import audit_now, fetch_results, insert_row, metric_trend, now_iso, result_getter
from vetora.errors import ValidationError
from vetora.hospital import get_admission, require_open_admission
from vetora.registry import require_active_staff
from vetora.results_hospital import ObservationChart, observation_from_row
from vetora.store import Store
from vetora.validation import (
    instant_or_now,
    optional_text,
    parse_temperature_tenths,
    require_actor,
    require_choice,
    require_limit,
    require_vitals,
)

APPETITES = ("normal", "reduced", "absent")
MENTATIONS = ("bright", "quiet", "dull", "stuporous", "comatose")
OBSERVATION_SELECT = (
    "SELECT o.id, o.admission_id, o.recorded_at, o.recorded_by,"
    " s.full_name AS recorded_by_name, o.temperature_tenths, o.heart_rate,"
    " o.respiratory_rate, o.pain_score, o.appetite, o.mentation, o.notes,"
    " o.created_by, o.created_at FROM observation_charts o"
    " JOIN staff s ON s.id = o.recorded_by"
)


def record_observation(
    store: Store,
    *,
    actor: str,
    admission_id: int,
    recorded_by: int,
    recorded_at: str | None = None,
    temperature_c: str | None = None,
    heart_rate: int | None = None,
    respiratory_rate: int | None = None,
    pain_score: int | None = None,
    appetite: str | None = None,
    mentation: str | None = None,
    notes: str | None = None,
) -> ObservationChart:
    actor = require_actor(actor)
    require_choice(appetite, APPETITES, field="appetite", include_value=False)
    require_choice(mentation, MENTATIONS, field="mentation", include_value=False)
    require_vitals(
        {"heart_rate": heart_rate, "respiratory_rate": respiratory_rate, "pain_score": pain_score}
    )
    tenths = parse_temperature_tenths(temperature_c) if temperature_c is not None else None
    clinical = (tenths, heart_rate, respiratory_rate, pain_score, appetite, mentation)
    if all(value is None for value in clinical):
        raise ValidationError("record at least one observation")
    clean_notes = optional_text(notes, field="notes", max_length=1000)
    stamp = instant_or_now(recorded_at, field="recorded at")
    if stamp > now_iso():
        raise ValidationError("recorded at must not be in the future")
    with store.transaction():
        admission = require_open_admission(store, admission_id)
        if stamp < admission["admitted_at"]:
            raise ValidationError("recorded at must not be before admission")
        require_active_staff(store, recorded_by)
        chart_id = insert_row(
            store,
            "INSERT INTO observation_charts (admission_id, recorded_at, recorded_by,"
            " temperature_tenths, heart_rate, respiratory_rate, pain_score,"
            " appetite, mentation, notes, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                admission_id,
                stamp,
                recorded_by,
                tenths,
                heart_rate,
                respiratory_rate,
                pain_score,
                appetite,
                mentation,
                clean_notes,
                actor,
                now_iso(),
            ),
        )
        audit_now(store, actor, "observation", "admission", admission_id, stamp)
    return get_observation(store, chart_id)


get_observation = result_getter(
    OBSERVATION_SELECT,
    where=" WHERE o.id = ?",
    id_field="observation id",
    label="observation chart",
    convert=observation_from_row,
)


def list_observations(
    store: Store, *, admission_id: int, limit: int = 200
) -> list[ObservationChart]:
    require_limit(limit)
    get_admission(store, admission_id)
    return fetch_results(
        store,
        OBSERVATION_SELECT + " WHERE o.admission_id = ? ORDER BY o.recorded_at, o.id LIMIT ?",
        (admission_id, limit),
        convert=observation_from_row,
    )


def observation_trend(store: Store, *, admission_id: int) -> dict[str, Any]:
    """Min/max/count/latest per charted metric over the stay."""
    get_admission(store, admission_id)
    metrics = (
        ("temperature_tenths", "temperature_c", 10),
        ("heart_rate", "heart_rate", 1),
        ("respiratory_rate", "respiratory_rate", 1),
        ("pain_score", "pain_score", 1),
    )
    trend = metric_trend(
        store,
        table="observation_charts",
        owner_column="admission_id",
        owner_id=admission_id,
        metrics=metrics,
    )
    return {"admission_id": admission_id, **trend}
