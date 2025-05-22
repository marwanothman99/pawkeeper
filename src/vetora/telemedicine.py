"""Telemedicine consultations and the consent gate that guards them.

A consult books one active veterinarian for one animal over video,
phone or chat. It has no room, so the branch is optional context (the
branch whose list the consult sits on), never a resource. The window
still occupies the veterinarian and the animal: the shared conflict
check in ``vetora.resource_conflicts`` covers tele consults alongside
appointments and surgery cases, so neither side can double-book the
other, half-open as everywhere else.

Consent is append-only (see ``vetora.telemedicine_records``): the
latest row per consult and type is the current position. Recording a
consent recomputes the consult's place in the state machine - the
gate is a granted ``treatment`` consent, plus a granted ``recording``
consent when recording was requested at booking; ``data_sharing`` is
recorded but never gates care. A consult whose gate is satisfied is
``ready`` and may start; one whose gate is not (nothing recorded, a
decline, a revocation) sits in ``consent_pending`` and cannot. If
consent is withdrawn mid-consult the consult stays ``in_progress``
with ``consent_revoked`` set: the wrap-up rule is that no new advice
or prescription reference may be added, only a plain note and then
completion or failure, until consent is granted again and the flag
clears.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import (
    audit_now,
    fetch_dict,
    fetch_dicts,
    insert_row,
    now_iso,
)
from vetora.registry import get_animal, require_active_veterinarian
from vetora.resource_conflicts import refuse_resource_conflicts
from vetora.store import Store
from vetora.validation import (
    format_instant,
    optional_text,
    parse_instant,
    require_actor,
    require_bounded_int,
    require_choice,
    require_limit,
    require_positive_id,
    require_text,
)

CHANNELS = ("video", "phone", "chat")
STATUSES = (
    "scheduled",
    "consent_pending",
    "ready",
    "in_progress",
    "completed",
    "cancelled",
    "no_show",
    "failed",
)
TERMINAL_STATUSES = ("completed", "cancelled", "no_show", "failed")
MIN_MINUTES = 5
MAX_MINUTES = 4 * 60

_SELECT = (
    "SELECT t.id, t.animal_id, a.name AS animal_name, a.owner_id,"
    " o.full_name AS owner_name, o.email AS owner_email,"
    " t.veterinarian_id, s.full_name AS veterinarian_name,"
    " t.branch_id, b.code AS branch_code, t.channel, t.starts_at, t.ends_at,"
    " t.status, t.reason, t.meeting_ref, t.recording_requested,"
    " t.consent_revoked, t.created_by, t.created_at, t.started_at,"
    " t.ended_at, t.outcome, t.follow_up_required, t.status_reason"
    " FROM tele_consults t JOIN animals a ON a.id = t.animal_id"
    " JOIN owners o ON o.id = a.owner_id JOIN staff s ON s.id = t.veterinarian_id"
    " LEFT JOIN branches b ON b.id = t.branch_id"
)
_BOOL_FIELDS = ("recording_requested", "consent_revoked", "follow_up_required")


def _present(row: dict[str, Any]) -> dict[str, Any]:
    for field in _BOOL_FIELDS:
        row[field] = bool(row[field])
    return row


def book_tele_consult(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    veterinarian_id: int,
    channel: str,
    starts_at: str,
    duration_minutes: int,
    reason: str,
    branch: str | int | None = None,
    meeting_ref: str | None = None,
    recording_requested: bool = False,
) -> dict[str, Any]:
    actor = require_actor(actor)
    require_choice(channel, CHANNELS, field="channel")
    clean_reason = require_text(reason, field="reason", max_length=300)
    clean_ref = optional_text(meeting_ref, field="meeting ref", max_length=500)
    minutes = require_bounded_int(
        duration_minutes, field="duration minutes", minimum=MIN_MINUTES, maximum=MAX_MINUTES
    )
    start = parse_instant(starts_at, field="starts at")
    end = start + timedelta(minutes=minutes)
    with store.transaction():
        get_animal(store, animal_id)
        require_active_veterinarian(store, veterinarian_id)
        branch_id = (
            int(resolve_branch(store, branch, require_active=True)["id"])
            if branch is not None
            else None
        )
        # No room is occupied; -1 can never match a real room id, so
        # only the veterinarian and animal arms of the check can fire.
        refuse_resource_conflicts(
            store,
            animal_id=animal_id,
            staff=((veterinarian_id, "veterinarian"),),
            room_id=-1,
            start=start,
            end=end,
        )
        consult_id = insert_row(
            store,
            "INSERT INTO tele_consults (animal_id, veterinarian_id, branch_id,"
            " channel, starts_at, ends_at, status, reason, meeting_ref,"
            " recording_requested, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, 'scheduled', ?, ?, ?, ?, ?)",
            (
                animal_id,
                veterinarian_id,
                branch_id,
                channel,
                format_instant(start),
                format_instant(end),
                clean_reason,
                clean_ref,
                1 if recording_requested else 0,
                actor,
                now_iso(),
            ),
        )
        audit_now(store, actor, "book", "tele_consult", consult_id, clean_reason)
    return get_tele_consult(store, consult_id)


def get_tele_consult(store: Store, consult_id: int) -> dict[str, Any]:
    require_positive_id(consult_id, field="tele consult id")
    return _present(
        fetch_dict(
            store,
            _SELECT + " WHERE t.id = ?",
            (consult_id,),
            missing=f"tele consult {consult_id} does not exist",
        )
    )


def list_tele_consults(
    store: Store,
    *,
    animal_id: int | None = None,
    veterinarian_id: int | None = None,
    status: str | None = None,
    channel: str | None = None,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    require_choice(status, STATUSES, field="status")
    require_choice(channel, CHANNELS, field="channel")
    require_limit(limit)
    rows = fetch_dicts(
        store,
        _SELECT + " WHERE (:animal IS NULL OR t.animal_id = :animal)"
        " AND (:vet IS NULL OR t.veterinarian_id = :vet)"
        " AND (:status IS NULL OR t.status = :status)"
        " AND (:channel IS NULL OR t.channel = :channel)"
        " AND (:branch IS NULL OR t.branch_id = :branch)"
        " ORDER BY t.starts_at, t.id LIMIT :limit",
        {
            "animal": animal_id,
            "vet": veterinarian_id,
            "status": status,
            "channel": channel,
            "branch": branch_filter_id(store, branch),
            "limit": limit,
        },
    )
    return [_present(row) for row in rows]


def latest_consent_statuses(store: Store, consult_id: int) -> dict[str, str]:
    """The current consent position: latest row per type wins."""
    rows = store.connection.execute(
        "SELECT consent_type, status FROM tele_consents WHERE consult_id = ? ORDER BY id",
        (consult_id,),
    ).fetchall()
    return {str(row[0]): str(row[1]) for row in rows}


def consent_gate_satisfied(consult: dict[str, Any], latest: dict[str, str]) -> bool:
    if latest.get("treatment") != "granted":
        return False
    return not consult["recording_requested"] or latest.get("recording") == "granted"


def refresh_consent_state(store: Store, consult: dict[str, Any]) -> str:
    """Re-place a consult after a consent row lands; returns its status.

    Before the consult starts the gate decides ``ready`` versus
    ``consent_pending``; mid-consult it only sets or clears the
    wrap-up flag. Terminal consults never move.
    """
    status = str(consult["status"])
    satisfied = consent_gate_satisfied(consult, latest_consent_statuses(store, int(consult["id"])))
    if status in ("scheduled", "consent_pending", "ready"):
        new_status = "ready" if satisfied else "consent_pending"
        if new_status != status:
            store.connection.execute(
                "UPDATE tele_consults SET status = ? WHERE id = ?",
                (new_status, consult["id"]),
            )
        return new_status
    if status == "in_progress":
        store.connection.execute(
            "UPDATE tele_consults SET consent_revoked = ? WHERE id = ?",
            (0 if satisfied else 1, consult["id"]),
        )
    return status
