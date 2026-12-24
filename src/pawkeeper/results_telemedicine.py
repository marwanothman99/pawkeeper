"""Typed telemedicine result shapes; see ``pawkeeper.results``.

Keys mirror the consult, consent and note SELECT lists plus the
derived keys presented beside them: a consent row's ``current``
(the latest row per consult and type is the position that stands)
and, on a freshly recorded consent, the ``consult_status`` the
recording re-placed the consult into. Converters present the
consult's 0/1 flags as booleans.
"""

from __future__ import annotations

from typing import TypedDict

from pawkeeper.common import row_converter
from pawkeeper.results import AnimalRefResult, AuditedResult, NotesResult, OwnerRefResult


class TeleConsult(AnimalRefResult, OwnerRefResult, AuditedResult):
    id: int
    owner_email: str
    veterinarian_id: int
    veterinarian_name: str
    branch_id: int | None
    branch_code: str | None
    channel: str
    starts_at: str
    ends_at: str
    status: str
    reason: str
    meeting_ref: str | None
    recording_requested: bool
    consent_revoked: bool
    started_at: str | None
    ended_at: str | None
    outcome: str | None
    follow_up_required: bool
    status_reason: str | None


class TeleConsent(OwnerRefResult, NotesResult):
    id: int
    consult_id: int
    consent_type: str
    status: str
    recorded_by: str
    recorded_at: str
    method: str
    current: bool


class RecordedTeleConsent(TeleConsent):
    """A consent just recorded, naming where it re-placed the consult."""

    consult_status: str


class TeleNote(TypedDict):
    id: int
    consult_id: int
    author: str
    kind: str
    body: str
    created_at: str


tele_consult_from_row = row_converter(
    TeleConsult, "recording_requested", "consent_revoked", "follow_up_required"
)
tele_consent_from_row = row_converter(TeleConsent)
tele_note_from_row = row_converter(TeleNote)
