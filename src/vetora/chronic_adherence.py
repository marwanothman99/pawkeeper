"""Medication adherence: one log per due day, taken or missed.

Logs sit inside the schedule window and never in the future; a
second log for the same day conflicts rather than overwriting, so
the record shows what was first reported. The report's percent is
taken over logged days in the window, computed in SQL; the missed
streak counts consecutive missed logged days back from the most
recent log. Unlogged days are neither taken nor missed: the clinic
only knows what was recorded.
"""

from __future__ import annotations

from datetime import date, timedelta

from vetora.chronic_medication import get_schedule
from vetora.common import audit_now, fetch_result, insert_or_conflict, now_iso
from vetora.errors import ValidationError
from vetora.results_chronic import AdherenceLog, AdherenceReport, adherence_from_row
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_date,
    require_actor,
    require_not_future,
    require_text,
    utc_today,
)


def log_adherence(
    store: Store,
    *,
    actor: str,
    schedule_id: int,
    due_on: str,
    taken: bool,
    recorded_by: str,
    note: str | None = None,
) -> AdherenceLog:
    actor = require_actor(actor)
    if not isinstance(taken, bool):
        raise ValidationError("taken must be true or false")
    due = require_not_future(parse_date(due_on, field="due on"), field="due on")
    recorder = require_text(recorded_by, field="recorded by", max_length=80)
    clean_note = optional_text(note, field="note", max_length=500)
    with store.transaction():
        schedule = get_schedule(store, schedule_id)
        if due < parse_date(schedule["starts_on"], field="starts on") or (
            schedule["ends_on"] is not None
            and due > parse_date(schedule["ends_on"], field="ends on")
        ):
            raise ValidationError(
                f"due on {due.isoformat()} is outside schedule {schedule_id}'s"
                f" window {schedule['starts_on']} to {schedule['ends_on'] or 'open-ended'}"
            )
        log_id = insert_or_conflict(
            store,
            "INSERT INTO adherence_logs (schedule_id, due_on, taken,"
            " recorded_by, recorded_at, note) VALUES (?, ?, ?, ?, ?, ?)",
            (schedule_id, due.isoformat(), int(taken), recorder, now_iso(), clean_note),
            conflict=(
                f"schedule {schedule_id} already has an adherence log" f" for {due.isoformat()}"
            ),
        )
        audit_now(
            store,
            actor,
            "log",
            "adherence_log",
            log_id,
            f"{due.isoformat()} {'taken' if taken else 'missed'}",
        )
    return fetch_result(
        store,
        "SELECT id, schedule_id, due_on, taken, recorded_by, recorded_at,"
        " note FROM adherence_logs WHERE id = ?",
        (log_id,),
        missing=f"adherence log {log_id} does not exist",
        convert=adherence_from_row,
    )


def adherence_report(
    store: Store,
    *,
    schedule_id: int,
    from_on: str | None = None,
    to_on: str | None = None,
) -> AdherenceReport:
    """Taken share of logged days in the window, plus the missed streak.

    The window defaults to the last 30 days ending today; both ends
    are inclusive and the percent is computed in SQL over the logs.
    """
    schedule = get_schedule(store, schedule_id)
    end = parse_date(to_on, field="to on") if to_on else utc_today()
    start = parse_date(from_on, field="from on") if from_on else end - timedelta(days=29)
    if end < start:
        raise ValidationError("to on must not be before from on")
    row = store.connection.execute(
        "SELECT COUNT(*), COALESCE(SUM(taken), 0),"
        " CASE WHEN COUNT(*) = 0 THEN NULL"
        " ELSE ROUND(100.0 * SUM(taken) / COUNT(*), 2) END"
        " FROM adherence_logs WHERE schedule_id = ?"
        " AND due_on BETWEEN ? AND ?",
        (schedule_id, start.isoformat(), end.isoformat()),
    ).fetchone()
    streak = 0
    for (taken,) in store.connection.execute(
        "SELECT taken FROM adherence_logs WHERE schedule_id = ?"
        " AND due_on BETWEEN ? AND ? ORDER BY due_on DESC, id DESC",
        (schedule_id, start.isoformat(), end.isoformat()),
    ):
        if taken:
            break
        streak += 1
    logged, taken_days = int(row[0]), int(row[1])
    return {
        "schedule_id": schedule_id,
        "condition_id": schedule["condition_id"],
        "drug_name": schedule["drug_name"],
        "from_on": start.isoformat(),
        "to_on": end.isoformat(),
        "logged_days": logged,
        "taken_days": taken_days,
        "missed_days": logged - taken_days,
        "adherence_percent": float(row[2]) if row[2] is not None else None,
        "missed_streak": streak,
    }


def condition_adherence_percent(
    store: Store, condition_id: int, *, start: date, end: date
) -> float | None:
    """Taken share across every schedule of a condition in a window."""
    row = store.connection.execute(
        "SELECT CASE WHEN COUNT(*) = 0 THEN NULL"
        " ELSE ROUND(100.0 * SUM(l.taken) / COUNT(*), 2) END"
        " FROM adherence_logs l"
        " JOIN medication_schedules m ON m.id = l.schedule_id"
        " WHERE m.condition_id = ? AND l.due_on BETWEEN ? AND ?",
        (condition_id, start.isoformat(), end.isoformat()),
    ).fetchone()
    return float(row[0]) if row[0] is not None else None
