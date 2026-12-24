"""Typed reminder-outbox and audit-log result shapes; see ``pawkeeper.results``.

Keys mirror the reminder and audit SELECT lists one for one. A
reminder's owner columns are nullable because a reminder can name no
owner (a custom outbox row); the generation summary is the counts
one idempotent generation run produced, not a stored row.
"""

from __future__ import annotations

from typing import TypedDict

from pawkeeper.common import row_converter
from pawkeeper.results import CreatedResult


class Reminder(CreatedResult):
    id: int
    kind: str
    entity: str
    entity_id: int
    owner_id: int | None
    owner_name: str | None
    owner_email: str | None
    channel: str
    due_at: str
    message: str
    status: str
    attempts: int
    last_error: str | None
    sent_at: str | None


class ReminderGeneration(TypedDict):
    created: int
    already_existing: int
    on: str
    within_days: int


class AuditEntry(CreatedResult):
    id: int
    actor: str
    action: str
    entity: str
    entity_id: int
    detail: str


reminder_from_row = row_converter(Reminder)
audit_entry_from_row = row_converter(AuditEntry)
