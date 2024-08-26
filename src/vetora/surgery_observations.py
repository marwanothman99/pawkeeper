"""Surgery observations: vitals timeline, trend summary, complications.

Vitals are range-checked per metric at record time and summarised in
SQL (min/max/latest per metric), never by loading the timeline into
Python. Temperature is stored as exact tenths of a degree.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from vetora.anaesthesia import ADMINISTER_STATUSES, DRUG_SELECT, drug_row
from vetora.clinical import SEVERITIES
from vetora.common import fetch_row, now_iso, row_dict
from vetora.errors import InvalidStateError, ValidationError
from vetora.store import Store
from vetora.surgery import get_case
from vetora.validation import (
    format_decimal,
    format_instant,
    parse_decimal,
    parse_instant,
    require_actor,
    require_choice,
    require_positive_id,
    require_text,
)

VITAL_RANGES: dict[str, tuple[int, int]] = {
    "heart_rate_bpm": (10, 300),
    "respiratory_rate": (2, 120),
    "spo2_percent": (50, 100),
    "systolic_bp": (40, 300),
    "diastolic_bp": (20, 200),
}


def record_vitals(
    store: Store,
    *,
    actor: str,
    case_id: int,
    recorded_at: str,
    heart_rate_bpm: int | None = None,
    respiratory_rate: int | None = None,
    spo2_percent: int | None = None,
    temperature_c: str | None = None,
    systolic_bp: int | None = None,
    diastolic_bp: int | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    stamp = format_instant(parse_instant(recorded_at, field="recorded at"))
    values = {
        "heart_rate_bpm": heart_rate_bpm,
        "respiratory_rate": respiratory_rate,
        "spo2_percent": spo2_percent,
        "systolic_bp": systolic_bp,
        "diastolic_bp": diastolic_bp,
    }
    for field, value in values.items():
        if value is not None:
            low, high = VITAL_RANGES[field]
            if not low <= value <= high:
                raise ValidationError(f"{field} must be between {low} and {high}, got {value}")
    if systolic_bp is not None and diastolic_bp is not None and systolic_bp <= diastolic_bp:
        raise ValidationError("systolic blood pressure must exceed diastolic")
    tenths = None
    if temperature_c is not None:
        degrees = parse_decimal(temperature_c, field="temperature c", max_places=1)
        tenths = int(degrees * 10)
        if not 300 <= tenths <= 450:
            raise ValidationError(
                f"temperature c must be between 30.0 and 45.0, got {temperature_c}"
            )
    if all(value is None for value in values.values()) and tenths is None:
        raise ValidationError("record at least one vital sign")
    with store.transaction():
        case = get_case(store, case_id)
        if case["status"] not in ADMINISTER_STATUSES:
            raise InvalidStateError(
                f"surgery case {case_id} is {case['status']};"
                " vitals are recorded from admission to recovery"
            )
        cursor = store.connection.execute(
            "INSERT INTO surgery_vitals (case_id, recorded_at, heart_rate_bpm,"
            " respiratory_rate, spo2_percent, temperature_c_tenths, systolic_bp,"
            " diastolic_bp, recorded_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                case_id,
                stamp,
                heart_rate_bpm,
                respiratory_rate,
                spo2_percent,
                tenths,
                systolic_bp,
                diastolic_bp,
                actor,
                now_iso(),
            ),
        )
        vitals_id = int(cursor.lastrowid or 0)
        store.audit(actor, "vitals", "surgery_case", case_id, stamp, now_iso())
    return _get_vitals(store, vitals_id)


def _vitals_row(row: Any) -> dict[str, Any]:
    vitals = row_dict(row)
    tenths = vitals.pop("temperature_c_tenths")
    vitals["temperature_c"] = format_decimal(Decimal(int(tenths)) / 10) if tenths else None
    return vitals


def _get_vitals(store: Store, vitals_id: int) -> dict[str, Any]:
    require_positive_id(vitals_id, field="vitals id")
    row = fetch_row(
        store,
        "SELECT id, case_id, recorded_at, heart_rate_bpm, respiratory_rate,"
        " spo2_percent, temperature_c_tenths, systolic_bp, diastolic_bp, recorded_by"
        " FROM surgery_vitals WHERE id = ?",
        (vitals_id,),
        missing=f"surgery vitals {vitals_id} does not exist",
    )
    return _vitals_row(row)


def vitals_trend(store: Store, case_id: int) -> dict[str, Any]:
    """Min/max/latest per metric, aggregated in SQL over the timeline."""
    get_case(store, case_id)
    metrics = (*VITAL_RANGES, "temperature_c_tenths")
    # Metric names come from the closed VITAL_RANGES tuple, never input.
    aggregates = ", ".join(
        f"MIN({metric}) AS {metric}_min, MAX({metric}) AS {metric}_max,"  # noqa: S608
        f" COUNT({metric}) AS {metric}_count,"
        f" (SELECT {metric} FROM surgery_vitals WHERE case_id = ?"
        f"  AND {metric} IS NOT NULL ORDER BY recorded_at DESC, id DESC LIMIT 1)"
        f" AS {metric}_latest"
        for metric in metrics
    )
    row = store.connection.execute(
        f"SELECT COUNT(*) AS observations, {aggregates}" " FROM surgery_vitals WHERE case_id = ?",  # noqa: S608
        (*[case_id] * len(metrics), case_id),
    ).fetchone()
    latest = store.connection.execute(
        "SELECT id, case_id, recorded_at, heart_rate_bpm, respiratory_rate,"
        " spo2_percent, temperature_c_tenths, systolic_bp, diastolic_bp, recorded_by"
        " FROM surgery_vitals WHERE case_id = ? ORDER BY recorded_at DESC, id DESC LIMIT 1",
        (case_id,),
    ).fetchone()
    summary: dict[str, Any] = {"case_id": case_id, "observations": int(row["observations"])}
    for metric in metrics:
        name = "temperature_c" if metric == "temperature_c_tenths" else metric
        scale = Decimal(10) if metric == "temperature_c_tenths" else Decimal(1)
        summary[name] = {
            "min": _scaled(row[f"{metric}_min"], scale),
            "max": _scaled(row[f"{metric}_max"], scale),
            "count": int(row[f"{metric}_count"]),
            "latest": _scaled(row[f"{metric}_latest"], scale),
        }
    summary["latest_recorded_at"] = latest["recorded_at"] if latest is not None else None
    return summary


def _scaled(value: Any, scale: Decimal) -> str | int | None:
    if value is None:
        return None
    return format_decimal(Decimal(int(value)) / scale) if scale != 1 else int(value)


def add_complication(
    store: Store,
    *,
    actor: str,
    case_id: int,
    description: str,
    severity: str = "moderate",
    recorded_at: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    require_choice(severity, SEVERITIES, field="severity")
    clean = require_text(description, field="description", max_length=1000)
    stamp = (
        format_instant(parse_instant(recorded_at, field="recorded at"))
        if recorded_at
        else now_iso()
    )
    with store.transaction():
        case = get_case(store, case_id)
        if case["status"] in ("scheduled", "postponed", "cancelled"):
            raise InvalidStateError(
                f"surgery case {case_id} is {case['status']};"
                " complications belong to a case that has started"
            )
        cursor = store.connection.execute(
            "INSERT INTO surgery_complications (case_id, recorded_at, severity,"
            " description, recorded_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (case_id, stamp, severity, clean, actor, now_iso()),
        )
        complication_id = int(cursor.lastrowid or 0)
        store.audit(actor, "complication", "surgery_case", case_id, severity, now_iso())
    return _get_complication(store, complication_id)


def _get_complication(store: Store, complication_id: int) -> dict[str, Any]:
    require_positive_id(complication_id, field="complication id")
    row = fetch_row(
        store,
        "SELECT id, case_id, recorded_at, severity, description, recorded_by,"
        " resolved_at, created_at FROM surgery_complications WHERE id = ?",
        (complication_id,),
        missing=f"complication {complication_id} does not exist",
    )
    return row_dict(row)


def resolve_complication(
    store: Store, *, actor: str, complication_id: int, resolved_at: str | None = None
) -> dict[str, Any]:
    actor = require_actor(actor)
    stamp = (
        format_instant(parse_instant(resolved_at, field="resolved at"))
        if resolved_at
        else now_iso()
    )
    with store.transaction():
        complication = _get_complication(store, complication_id)
        if complication["resolved_at"] is not None:
            raise InvalidStateError(f"complication {complication_id} is already resolved")
        if stamp < str(complication["recorded_at"]):
            raise ValidationError("resolved at must not be before it was recorded")
        store.connection.execute(
            "UPDATE surgery_complications SET resolved_at = ? WHERE id = ?",
            (stamp, complication_id),
        )
        store.audit(
            actor,
            "complication_resolved",
            "surgery_case",
            int(complication["case_id"]),
            "",
            now_iso(),
        )
    return _get_complication(store, complication_id)


def surgery_record(store: Store, case_id: int) -> dict[str, Any]:
    """The full case record: case, drugs, vitals timeline, complications."""
    case = get_case(store, case_id)
    drugs = store.connection.execute(
        DRUG_SELECT + " WHERE d.case_id = ? ORDER BY d.id", (case_id,)
    ).fetchall()
    vitals = store.connection.execute(
        "SELECT id, case_id, recorded_at, heart_rate_bpm, respiratory_rate,"
        " spo2_percent, temperature_c_tenths, systolic_bp, diastolic_bp, recorded_by"
        " FROM surgery_vitals WHERE case_id = ? ORDER BY recorded_at, id",
        (case_id,),
    ).fetchall()
    complications = store.connection.execute(
        "SELECT id, case_id, recorded_at, severity, description, recorded_by,"
        " resolved_at, created_at FROM surgery_complications"
        " WHERE case_id = ? ORDER BY recorded_at, id",
        (case_id,),
    ).fetchall()
    return {
        "case": case,
        "drugs": [drug_row(row) for row in drugs],
        "vitals": [_vitals_row(row) for row in vitals],
        "vitals_trend": vitals_trend(store, case_id),
        "complications": [row_dict(row) for row in complications],
    }
