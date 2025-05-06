"""Monitoring readings and flare episodes for chronic conditions.

A reading is one measured value in integer milli-units, from the
clinic, the owner's home monitoring or a lab order. The lab link,
when given, must be the same animal's order and the source must say
``lab`` - a home glucose curve cannot borrow a lab order's
authority. ``in_target`` is derived on read from the condition's
target range, never stored or typed, so correcting a target
re-judges history consistently.

A flare is an exacerbation episode: started, then ended. One flare
may be open per condition at a time, so an ongoing episode cannot
be double-counted in summaries.
"""

from __future__ import annotations

from datetime import datetime, timezone

from vetora.chronic import get_condition, require_open_condition
from vetora.chronic_metrics import METRICS, require_metric_unit, require_value_milli
from vetora.common import (
    audit_now,
    fetch_result,
    fetch_results,
    insert_or_conflict,
    now_iso,
    require_same_animal,
)
from vetora.errors import InvalidStateError, ValidationError
from vetora.lab import get_lab_order
from vetora.results_chronic import (
    FlareEpisode,
    MonitoringReading,
    flare_from_row,
    reading_from_row,
)
from vetora.store import Store
from vetora.validation import (
    format_instant,
    optional_text,
    parse_date,
    parse_instant,
    require_actor,
    require_choice,
    require_limit,
    require_not_future,
    require_positive_id,
    require_text,
)

READING_SOURCES = ("clinic", "home", "lab")
FLARE_SEVERITIES = ("mild", "moderate", "severe")

READING_SELECT = (
    "SELECT r.id, r.condition_id, r.metric, r.value_milli, r.unit,"
    " r.recorded_at, r.source, r.recorded_by, r.lab_order_id,"
    " r.created_at, c.target_metric AS _target_metric,"
    " c.target_unit AS _target_unit,"
    " c.target_low_milli AS _target_low_milli,"
    " c.target_high_milli AS _target_high_milli"
    " FROM monitoring_readings r"
    " JOIN chronic_conditions c ON c.id = r.condition_id"
)
FLARE_SELECT = (
    "SELECT id, condition_id, started_on, ended_on, severity, signs,"
    " treatment_notes, recorded_by, created_at FROM flare_episodes"
)


def record_reading(
    store: Store,
    *,
    actor: str,
    condition_id: int,
    metric: str,
    value_milli: int,
    unit: str,
    recorded_by: str,
    recorded_at: str | None = None,
    source: str = "clinic",
    lab_order_id: int | None = None,
) -> MonitoringReading:
    actor = require_actor(actor)
    clean_unit = require_metric_unit(metric, unit)
    value = require_value_milli(metric, value_milli)
    require_choice(source, READING_SOURCES, field="source")
    recorder = require_text(recorded_by, field="recorded by", max_length=80)
    stamp = (
        parse_instant(recorded_at, field="recorded at")
        if recorded_at
        else datetime.now(timezone.utc)
    )
    if stamp > datetime.now(timezone.utc):
        raise ValidationError("recorded at must not be in the future")
    if lab_order_id is not None and source != "lab":
        raise ValidationError("a lab order link needs source 'lab'")
    with store.transaction():
        condition = require_open_condition(store, condition_id)
        if stamp.date() < parse_date(condition["diagnosed_on"], field="diagnosed on"):
            raise ValidationError("recorded at must not be before the diagnosis")
        if lab_order_id is not None:
            order = get_lab_order(store, lab_order_id)
            require_same_animal(order, condition["animal_id"], label="lab order")
        reading_id = insert_or_conflict(
            store,
            "INSERT INTO monitoring_readings (condition_id, metric,"
            " value_milli, unit, recorded_at, source, recorded_by,"
            " lab_order_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                condition_id,
                metric,
                value,
                clean_unit,
                format_instant(stamp),
                source,
                recorder,
                lab_order_id,
                now_iso(),
            ),
            conflict="monitoring reading conflicts with an existing record",
        )
        audit_now(store, actor, "record", "monitoring_reading", reading_id, f"{metric} {value}")
    return fetch_result(
        store,
        READING_SELECT + " WHERE r.id = ?",
        (reading_id,),
        missing=f"monitoring reading {reading_id} does not exist",
        convert=reading_from_row,
    )


def list_readings(
    store: Store,
    *,
    condition_id: int,
    metric: str | None = None,
    limit: int = 200,
) -> list[MonitoringReading]:
    get_condition(store, condition_id)
    require_choice(metric, METRICS, field="metric", include_value=False)
    require_limit(limit)
    return fetch_results(
        store,
        READING_SELECT + " WHERE r.condition_id = :condition"
        " AND (:metric IS NULL OR r.metric = :metric)"
        " ORDER BY r.recorded_at DESC, r.id DESC LIMIT :limit",
        {"condition": condition_id, "metric": metric, "limit": limit},
        convert=reading_from_row,
    )


def latest_readings(store: Store, condition_id: int) -> list[MonitoringReading]:
    """The newest reading per metric for one condition, set-based."""
    return fetch_results(
        store,
        READING_SELECT + " WHERE r.condition_id = ? AND r.id = ("  # noqa: S608
        " SELECT r2.id FROM monitoring_readings r2"
        " WHERE r2.condition_id = r.condition_id AND r2.metric = r.metric"
        " ORDER BY r2.recorded_at DESC, r2.id DESC LIMIT 1)"
        " ORDER BY r.metric",
        (condition_id,),
        convert=reading_from_row,
    )


def start_flare(
    store: Store,
    *,
    actor: str,
    condition_id: int,
    started_on: str,
    severity: str,
    signs: str,
    recorded_by: str,
    treatment_notes: str | None = None,
) -> FlareEpisode:
    actor = require_actor(actor)
    require_choice(severity, FLARE_SEVERITIES, field="severity")
    started = require_not_future(parse_date(started_on, field="started on"), field="started on")
    clean_signs = require_text(signs, field="signs", max_length=1000)
    recorder = require_text(recorded_by, field="recorded by", max_length=80)
    clean_notes = optional_text(treatment_notes, field="treatment notes", max_length=2000)
    with store.transaction():
        condition = require_open_condition(store, condition_id)
        if started < parse_date(condition["diagnosed_on"], field="diagnosed on"):
            raise ValidationError("flare must not start before the diagnosis")
        open_flare = store.connection.execute(
            "SELECT id FROM flare_episodes WHERE condition_id = ?" " AND ended_on IS NULL",
            (condition_id,),
        ).fetchone()
        if open_flare is not None:
            raise InvalidStateError(
                f"flare {open_flare[0]} is still open for condition {condition_id};"
                " end it before starting another"
            )
        flare_id = insert_or_conflict(
            store,
            "INSERT INTO flare_episodes (condition_id, started_on,"
            " severity, signs, treatment_notes, recorded_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                condition_id,
                started.isoformat(),
                severity,
                clean_signs,
                clean_notes,
                recorder,
                now_iso(),
            ),
            conflict="flare episode conflicts with an existing record",
        )
        audit_now(store, actor, "start", "flare_episode", flare_id, severity)
    return get_flare(store, flare_id)


def get_flare(store: Store, flare_id: int) -> FlareEpisode:
    require_positive_id(flare_id, field="flare id")
    return fetch_result(
        store,
        FLARE_SELECT + " WHERE id = ?",
        (flare_id,),
        missing=f"flare episode {flare_id} does not exist",
        convert=flare_from_row,
    )


def end_flare(
    store: Store,
    *,
    actor: str,
    flare_id: int,
    ended_on: str,
    treatment_notes: str | None = None,
) -> FlareEpisode:
    actor = require_actor(actor)
    ended = require_not_future(parse_date(ended_on, field="ended on"), field="ended on")
    clean_notes = optional_text(treatment_notes, field="treatment notes", max_length=2000)
    with store.transaction():
        flare = get_flare(store, flare_id)
        if flare["ended_on"] is not None:
            raise InvalidStateError(f"flare {flare_id} already ended on {flare['ended_on']}")
        if ended < parse_date(flare["started_on"], field="started on"):
            raise ValidationError("ended on must not be before the flare started")
        store.connection.execute(
            "UPDATE flare_episodes SET ended_on = ?,"
            " treatment_notes = COALESCE(?, treatment_notes) WHERE id = ?",
            (ended.isoformat(), clean_notes, flare_id),
        )
        audit_now(store, actor, "end", "flare_episode", flare_id, ended.isoformat())
    return get_flare(store, flare_id)


def list_flares(store: Store, *, condition_id: int, limit: int = 200) -> list[FlareEpisode]:
    get_condition(store, condition_id)
    require_limit(limit)
    return fetch_results(
        store,
        FLARE_SELECT + " WHERE condition_id = ?" " ORDER BY started_on DESC, id DESC LIMIT ?",
        (condition_id, limit),
        convert=flare_from_row,
    )
