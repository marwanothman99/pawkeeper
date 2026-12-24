"""Typed referral result shapes; see ``pawkeeper.results``.

Keys mirror the referral, document and note SELECT lists plus the
derived keys presented beside them: an awaiting referral's
``days_waiting`` and ``overdue`` judgement against the as-of date,
and the awaiting report's urgency/destination counts, which cover
every match rather than just the page returned.
"""

from __future__ import annotations

from typing import TypedDict

from pawkeeper.common import row_converter
from pawkeeper.results import AnimalRefResult, AuditedResult


class Referral(AnimalRefResult, AuditedResult):
    id: int
    owner_id: int
    from_branch_id: int
    from_branch_code: str
    to_branch_id: int | None
    to_branch_code: str | None
    external_specialist: str | None
    referring_vet_id: int
    referring_vet_name: str
    receiving_vet_id: int | None
    receiving_vet_name: str | None
    specialty: str
    urgency: str
    reason: str
    clinical_summary: str
    status: str
    sent_at: str | None
    sent_by: str | None
    responded_at: str | None
    responded_by: str | None
    appointment_id: int | None
    appointment_starts_at: str | None
    outcome: str | None
    decline_reason: str | None
    cancel_reason: str | None
    updated_at: str
    expires_on: str
    document_count: int
    note_count: int


class AwaitingReferral(Referral):
    days_waiting: int
    overdue: bool


class ReferralDestination(TypedDict):
    destination: str
    referrals: int
    overdue: int


class AwaitingReferrals(TypedDict):
    as_of: str
    awaiting: int
    overdue: int
    by_urgency: dict[str, int]
    overdue_by_urgency: dict[str, int]
    by_destination: list[ReferralDestination]
    referrals: list[AwaitingReferral]


class ReferralDocument(TypedDict):
    id: int
    referral_id: int
    kind: str
    reference: str
    recorded_by: str
    created_at: str


class ReferralNote(TypedDict):
    id: int
    referral_id: int
    author: str
    body: str
    created_at: str


class ExpiredReferrals(TypedDict):
    on: str
    expired: int
    referral_ids: list[int]


referral_from_row = row_converter(Referral)
awaiting_referral_from_row = row_converter(AwaitingReferral)
referral_destination_from_row = row_converter(ReferralDestination)
referral_document_from_row = row_converter(ReferralDocument)
referral_note_from_row = row_converter(ReferralNote)
