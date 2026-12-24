"""Typed communication result shapes; see ``pawkeeper.results``.

Keys mirror the preference and consent SELECT lists plus the
derived keys presented beside them: a preference row's
``is_default`` (absence of a stated row reads as the defaults,
never as a choice) and a consent row's ``current`` (the latest row
per owner and purpose is the position that stands). The contact
decision is the ``can_contact`` judgement: allowed, deliverable
now, and the reason either way. Converters present 0/1 flags as
booleans.
"""

from __future__ import annotations

from typing import TypedDict

from pawkeeper.common import row_converter
from pawkeeper.results import NotesResult, OwnerRefResult


class OwnerPreferences(OwnerRefResult):
    preferred_channel: str
    language: str
    marketing_opt_in: bool
    appointment_reminders: bool
    lab_notifications: bool
    quiet_hours_start: str | None
    quiet_hours_end: str | None
    updated_by: str | None
    updated_at: str | None
    is_default: bool


class CommunicationConsent(OwnerRefResult, NotesResult):
    id: int
    purpose: str
    status: str
    method: str
    recorded_by: str
    recorded_at: str
    current: bool


class ContactDecision(TypedDict):
    owner_id: int
    purpose: str
    channel: str
    allowed: bool
    deliverable_now: bool
    reason: str
    consent_status: str | None
    preferred_channel: str
    in_quiet_hours: bool
    scheduled_after: str | None
    at: str


owner_preferences_from_row = row_converter(
    OwnerPreferences, "marketing_opt_in", "appointment_reminders", "lab_notifications"
)
communication_consent_from_row = row_converter(CommunicationConsent, "current")
