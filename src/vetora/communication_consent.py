"""Communication consent records and the ``can_contact`` decision.

Consent rows are append-only and the latest per owner and purpose is
current: re-recording the held position refuses, only a granted
consent can be revoked, and a granted consent is withdrawn by
revoking it, not by declining after the fact.

``can_contact`` is the one decision every outbound message goes
through, and its model is deliberately honest rather than maximal:
marketing is strict (the owner must have opted in *and* hold a
granted marketing consent), while transactional purposes
(appointment, lab, billing) are allowed unless the owner explicitly
declined or revoked that purpose, because a clinic must still be
able to tell an owner their animal's results are ready. The
appointment/lab preference toggles switch those two purposes off,
and a preferred channel of ``none`` blocks everything except
billing, which the clinic may still need to pursue. Quiet hours
defer rather than block, so the decision reports
``deliverable_now`` and ``scheduled_after`` separately from
``allowed``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from vetora.common import bool_fields, fetch_dicts, now_iso
from vetora.communications import (
    PREFERRED_CHANNELS,
    PURPOSES,
    get_owner_preferences,
    quiet_hours_end,
)
from vetora.errors import InvalidStateError
from vetora.registry import get_owner
from vetora.store import Store
from vetora.validation import (
    format_instant,
    optional_text,
    parse_instant,
    require_actor,
    require_choice,
)

CONSENT_STATUSES = ("granted", "declined", "revoked")
CONSENT_METHODS = ("verbal", "written", "electronic")

_CONSENT_SELECT = (
    "SELECT c.id, c.owner_id, o.full_name AS owner_name, c.purpose, c.status,"
    " c.method, c.recorded_by, c.recorded_at, c.notes,"
    " c.id = (SELECT MAX(latest.id) FROM communication_consents latest"
    " WHERE latest.owner_id = c.owner_id AND latest.purpose = c.purpose) AS current"
    " FROM communication_consents c JOIN owners o ON o.id = c.owner_id"
)


def latest_consent_status(store: Store, owner_id: int, purpose: str) -> str | None:
    row = store.connection.execute(
        "SELECT status FROM communication_consents WHERE owner_id = ? AND purpose = ?"
        " ORDER BY id DESC LIMIT 1",
        (owner_id, purpose),
    ).fetchone()
    return None if row is None else str(row[0])


def record_communication_consent(
    store: Store,
    *,
    actor: str,
    owner_id: int,
    purpose: str,
    status: str,
    method: str,
    notes: str | None = None,
    at: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    require_choice(purpose, PURPOSES, field="purpose")
    require_choice(status, CONSENT_STATUSES, field="consent status")
    require_choice(method, CONSENT_METHODS, field="consent method")
    clean_notes = optional_text(notes, field="notes", max_length=500)
    stamp = format_instant(parse_instant(at, field="at")) if at is not None else now_iso()
    with store.transaction():
        get_owner(store, owner_id)
        current = latest_consent_status(store, owner_id, purpose)
        if status == current:
            raise InvalidStateError(f"owner {owner_id} {purpose} consent is already {status}")
        if status == "revoked" and current != "granted":
            raise InvalidStateError(
                f"owner {owner_id} {purpose} consent is {current or 'not recorded'};"
                " only a granted consent can be revoked"
            )
        if status == "declined" and current == "granted":
            raise InvalidStateError(
                f"owner {owner_id} {purpose} consent is granted;"
                " revoke it rather than declining after the fact"
            )
        cursor = store.connection.execute(
            "INSERT INTO communication_consents (owner_id, purpose, status, method,"
            " recorded_by, recorded_at, notes) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (owner_id, purpose, status, method, actor, stamp, clean_notes),
        )
        consent_id = int(cursor.lastrowid or 0)
        store.audit(
            actor, "consent", "communication_consent", consent_id, f"{purpose}:{status}", stamp
        )
    return list_communication_consents(store, owner_id, purpose=purpose)[-1]


def list_communication_consents(
    store: Store, owner_id: int, *, purpose: str | None = None
) -> list[dict[str, Any]]:
    get_owner(store, owner_id)
    require_choice(purpose, PURPOSES, field="purpose")
    rows = fetch_dicts(
        store,
        _CONSENT_SELECT + " WHERE c.owner_id = ? AND (? IS NULL OR c.purpose = ?) ORDER BY c.id",
        (owner_id, purpose, purpose),
    )
    return [bool_fields(row, "current") for row in rows]


def _block_reason(
    preferences: dict[str, Any], purpose: str, channel: str, consent: str | None
) -> str | None:
    if channel == "none":
        return "channel_none"
    if preferences["preferred_channel"] == "none" and purpose != "billing":
        return "preferred_channel_none"
    if purpose == "marketing":
        if not preferences["marketing_opt_in"]:
            return "marketing_not_opted_in"
        if consent != "granted":
            return "marketing_consent_not_granted"
        return None
    if consent in ("declined", "revoked"):
        return f"{purpose}_consent_{consent}"
    toggle = {"appointment": "appointment_reminders", "lab": "lab_notifications"}.get(purpose)
    if toggle is not None and not preferences[toggle]:
        return f"{toggle}_off"
    return None


def can_contact(
    store: Store,
    *,
    owner_id: int,
    purpose: str,
    channel: str,
    at: str | None = None,
) -> dict[str, Any]:
    """The outbound decision: allowed, and if so, deliverable when."""
    require_choice(purpose, PURPOSES, field="purpose")
    require_choice(channel, PREFERRED_CHANNELS, field="channel")
    preferences = get_owner_preferences(store, owner_id)
    consent = latest_consent_status(store, owner_id, purpose)
    moment = parse_instant(at, field="at") if at is not None else datetime.now(timezone.utc)
    blocked = _block_reason(preferences, purpose, channel, consent)
    quiet_end = quiet_hours_end(preferences, moment)
    return {
        "owner_id": owner_id,
        "purpose": purpose,
        "channel": channel,
        "allowed": blocked is None,
        "deliverable_now": blocked is None and quiet_end is None,
        "reason": blocked or ("quiet_hours" if quiet_end is not None else "ok"),
        "consent_status": consent,
        "preferred_channel": preferences["preferred_channel"],
        "in_quiet_hours": quiet_end is not None,
        "scheduled_after": format_instant(quiet_end) if quiet_end is not None else None,
        "at": format_instant(moment),
    }
