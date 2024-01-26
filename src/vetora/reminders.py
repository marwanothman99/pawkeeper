"""Reminder outbox: generated from due work, dispatched externally.

Vetora makes no network calls, so reminders are an outbox: generation
collects what owners should hear about (appointments, boosters, care
plans, unpaid invoices, abnormal lab results, expiring policies,
upcoming surgery cases) into pending rows with
dedupe keys, an external sender delivers them, and the outcome is
marked back. Regenerating never duplicates a reminder.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from vetora.common import now_iso, row_dict
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.store import Store
from vetora.validation import (
    format_instant,
    require_actor,
    require_choice,
    require_text,
    utc_midnight,
)

REMINDER_KINDS = (
    "appointment",
    "vaccination",
    "care_plan",
    "invoice",
    "lab_abnormal",
    "policy_expiry",
    "surgery",
    "surgery_followup",
    "custom",
)
REMINDER_STATUSES = ("pending", "sent", "failed", "cancelled")
REMINDER_CHANNELS = ("email", "sms", "phone")

_SELECT = (
    "SELECT r.id, r.kind, r.entity, r.entity_id, r.owner_id,"
    " o.full_name AS owner_name, o.email AS owner_email, r.channel, r.due_at,"
    " r.message, r.status, r.attempts, r.last_error, r.sent_at, r.created_at"
    " FROM reminders r LEFT JOIN owners o ON o.id = r.owner_id"
)


def create_reminder(
    store: Store,
    *,
    kind: str,
    entity: str,
    entity_id: int,
    owner_id: int | None,
    due_at: str,
    message: str,
    dedupe_key: str,
) -> bool:
    cursor = store.connection.execute(
        "INSERT OR IGNORE INTO reminders (kind, entity, entity_id, owner_id, channel,"
        " due_at, message, dedupe_key, status, created_at)"
        " VALUES (?, ?, ?, ?, 'email', ?, ?, ?, 'pending', ?)",
        (kind, entity, entity_id, owner_id, due_at, message, dedupe_key, now_iso()),
    )
    return cursor.rowcount > 0


def generate_reminders(
    store: Store, *, actor: str, on_date: str, within_days: int = 7
) -> dict[str, Any]:
    """Collect reminders for work due in the window; idempotent.

    One UNION query gathers every source with its message and dedupe
    key, so generation is set-based and each source is one SELECT.
    """
    actor = require_actor(actor)
    if not 0 <= within_days <= 90:
        raise ValidationError("within days must be between 0 and 90")
    start = utc_midnight(on_date)
    end = start + timedelta(days=within_days + 1)
    start_stamp, end_stamp = format_instant(start), format_instant(end)
    created = skipped = 0
    with store.transaction():
        rows = store.connection.execute(
            "SELECT 'appointment' AS kind, 'appointment' AS entity, ap.id AS entity_id,"
            " a.owner_id, ap.starts_at AS due_at,"
            " 'Appointment for ' || a.name || ' at ' || ap.starts_at AS message,"
            " 'appointment:' || ap.id || ':' || substr(ap.starts_at, 1, 10) AS dedupe_key"
            " FROM appointments ap JOIN animals a ON a.id = ap.animal_id"
            " WHERE ap.status = 'booked' AND ap.starts_at >= ? AND ap.starts_at < ?"
            " UNION ALL"
            " SELECT 'care_plan', 'care_plan', p.id, a.owner_id,"
            " p.next_due_on || 'T09:00:00Z',"
            " p.name || ' due for ' || a.name || ' on ' || p.next_due_on,"
            " 'care_plan:' || p.id || ':' || p.next_due_on"
            " FROM care_plans p JOIN animals a ON a.id = p.animal_id"
            " WHERE p.status = 'active' AND p.next_due_on >= ? AND p.next_due_on < ?"
            " UNION ALL"
            " SELECT 'invoice', 'invoice', t.id, t.owner_id, ?,"
            " 'Invoice ' || t.id || ' has an outstanding balance',"
            " 'invoice:' || t.id || ':' || ?"
            " FROM invoice_totals t"
            " WHERE t.status IN ('issued', 'partially_paid') AND t.balance_cents > 0"
            " UNION ALL"
            " SELECT 'lab_abnormal', 'lab_result', r.id, a.owner_id, ?,"
            " 'Abnormal lab result for ' || a.name || ': ' || r.analyte"
            " || ' (' || r.flag || ')',"
            " 'lab_abnormal:' || r.id"
            " FROM lab_results r JOIN lab_orders o ON o.id = r.order_id"
            " JOIN animals a ON a.id = o.animal_id"
            " WHERE r.flag != 'normal' AND r.resulted_at >= ? AND r.resulted_at < ?"
            " UNION ALL"
            " SELECT 'policy_expiry', 'policy', p.id, a.owner_id,"
            " p.ends_on || 'T09:00:00Z',"
            " 'Policy ' || p.policy_number || ' for ' || a.name"
            " || ' expires on ' || p.ends_on,"
            " 'policy_expiry:' || p.id || ':' || p.ends_on"
            " FROM policies p JOIN animals a ON a.id = p.animal_id"
            " WHERE p.status = 'active' AND p.ends_on >= ? AND p.ends_on < ?"
            " UNION ALL"
            " SELECT 'surgery', 'surgery_case', c.id, a.owner_id, c.starts_at,"
            " 'Surgery for ' || a.name || ' (' || pr.name || ') at ' || c.starts_at,"
            " 'surgery:' || c.id || ':' || substr(c.starts_at, 1, 10)"
            " FROM surgery_cases c JOIN animals a ON a.id = c.animal_id"
            " JOIN surgery_procedures pr ON pr.id = c.procedure_id"
            " WHERE c.status IN ('scheduled', 'admitted')"
            " AND c.starts_at >= ? AND c.starts_at < ?",
            (
                start_stamp,
                end_stamp,
                on_date,
                end.date().isoformat(),
                start_stamp,
                on_date,
                start_stamp,
                format_instant(start - timedelta(days=within_days)),
                end_stamp,
                on_date,
                end.date().isoformat(),
                start_stamp,
                end_stamp,
            ),
        ).fetchall()
        for row in rows:
            inserted = create_reminder(
                store,
                kind=str(row["kind"]),
                entity=str(row["entity"]),
                entity_id=int(row["entity_id"]),
                owner_id=int(row["owner_id"]),
                due_at=str(row["due_at"]),
                message=str(row["message"]),
                dedupe_key=str(row["dedupe_key"]),
            )
            created += 1 if inserted else 0
            skipped += 0 if inserted else 1
        store.audit(
            actor,
            "generate",
            "reminder",
            0,
            f"{created} created, {skipped} existing",
            now_iso(),
        )
    return {
        "created": created,
        "already_existing": skipped,
        "on": on_date,
        "within_days": within_days,
    }


def list_reminders(
    store: Store, *, status: str | None = "pending", limit: int = 200
) -> list[dict[str, Any]]:
    require_choice(status, REMINDER_STATUSES, field="status", include_value=False)
    if limit <= 0:
        raise ValidationError("limit must be positive")
    rows = store.connection.execute(
        _SELECT + " WHERE (? IS NULL OR r.status = ?) ORDER BY r.due_at, r.id LIMIT ?",
        (status, status, limit),
    ).fetchall()
    return [row_dict(row) for row in rows]


def _get(store: Store, reminder_id: int) -> dict[str, Any]:
    if reminder_id <= 0:
        raise ValidationError("reminder id must be a positive id")
    row = store.connection.execute(_SELECT + " WHERE r.id = ?", (reminder_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"reminder {reminder_id} does not exist")
    return row_dict(row)


def mark_reminder(
    store: Store, *, actor: str, reminder_id: int, outcome: str, error: str | None = None
) -> dict[str, Any]:
    """Record the external sender's outcome; failures stay retryable."""
    actor = require_actor(actor)
    require_choice(outcome, ("sent", "failed", "cancelled"), field="outcome", include_value=False)
    clean_error = require_text(error, field="error", max_length=500) if error else None
    if outcome == "failed" and clean_error is None:
        raise ValidationError("a failed reminder needs the sender error")
    with store.transaction():
        reminder = _get(store, reminder_id)
        if reminder["status"] in ("sent", "cancelled"):
            raise InvalidStateError(f"reminder {reminder_id} is {reminder['status']} and final")
        store.connection.execute(
            "UPDATE reminders SET status = ?, attempts = attempts + 1,"
            " last_error = ?, sent_at = ? WHERE id = ?",
            (
                outcome,
                clean_error if outcome == "failed" else None,
                now_iso() if outcome == "sent" else None,
                reminder_id,
            ),
        )
        store.audit(actor, outcome, "reminder", reminder_id, clean_error or "", now_iso())
    return _get(store, reminder_id)
