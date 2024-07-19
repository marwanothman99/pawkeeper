"""Consent records and the note timeline for tele consults.

Consent rows are append-only: granting, declining and revoking each
write a new row, and the latest row per consult and type is the
current position (``current`` in listings), so the history of what
the owner agreed to, and when they changed their mind, is never
rewritten. Only a granted consent can be revoked, a granted consent
is withdrawn by revoking it rather than declining after the fact, and
re-recording the position already held refuses. The consenting owner
is derived from the animal; naming a different owner refuses, because
only the animal's owner can consent for it.

Notes are the consult timeline. A plain ``note`` may be added before,
during or after (as an addendum to a completed consult); ``advice``
and ``prescription_ref`` - a reference to a prescription issued
through the usual clinical route, not prescribing itself - belong to
a consult that is under way or completed. While consent stands
withdrawn mid-consult (the wrap-up rule in ``vetora.telemedicine``)
only plain notes may be added.
"""

from __future__ import annotations

from typing import Any

from vetora.common import fetch_dicts, fetch_row, now_iso, row_dict
from vetora.errors import InvalidStateError, ValidationError
from vetora.store import Store
from vetora.telemedicine import (
    TERMINAL_STATUSES,
    get_tele_consult,
    latest_consent_statuses,
    refresh_consent_state,
)
from vetora.validation import (
    format_instant,
    optional_text,
    parse_instant,
    require_actor,
    require_choice,
    require_text,
)

CONSENT_TYPES = ("recording", "data_sharing", "treatment")
CONSENT_STATUSES = ("granted", "declined", "revoked")
CONSENT_METHODS = ("verbal", "written", "electronic")
NOTE_KINDS = ("note", "advice", "prescription_ref")

_CONSENT_SELECT = (
    "SELECT c.id, c.consult_id, c.owner_id, o.full_name AS owner_name,"
    " c.consent_type, c.status, c.recorded_by, c.recorded_at, c.method, c.notes"
    " FROM tele_consents c JOIN owners o ON o.id = c.owner_id"
)
_NOTE_SELECT = "SELECT id, consult_id, author, kind, body, created_at FROM tele_notes"


def _check_consent_move(consult_id: int, consent_type: str, current: str | None, new: str) -> None:
    if new == current:
        raise InvalidStateError(
            f"tele consult {consult_id} {consent_type} consent is already {new}"
        )
    if new == "revoked" and current != "granted":
        raise InvalidStateError(
            f"tele consult {consult_id} {consent_type} consent is"
            f" {current or 'not recorded'}; only a granted consent can be revoked"
        )
    if new == "declined" and current == "granted":
        raise InvalidStateError(
            f"tele consult {consult_id} {consent_type} consent is granted;"
            " revoke it rather than declining after the fact"
        )


def record_consent(
    store: Store,
    *,
    actor: str,
    consult_id: int,
    consent_type: str,
    status: str,
    method: str,
    owner_id: int | None = None,
    notes: str | None = None,
    at: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    require_choice(consent_type, CONSENT_TYPES, field="consent type")
    require_choice(status, CONSENT_STATUSES, field="consent status")
    require_choice(method, CONSENT_METHODS, field="consent method")
    clean_notes = optional_text(notes, field="notes", max_length=500)
    stamp = format_instant(parse_instant(at, field="at")) if at is not None else now_iso()
    with store.transaction():
        consult = get_tele_consult(store, consult_id)
        if consult["status"] in TERMINAL_STATUSES:
            raise InvalidStateError(
                f"tele consult {consult_id} is {consult['status']};"
                " consent can no longer be recorded"
            )
        if owner_id is not None and owner_id != consult["owner_id"]:
            raise ValidationError(
                f"owner {owner_id} cannot consent for animal {consult['animal_id']};"
                f" its owner is {consult['owner_id']}"
            )
        current = latest_consent_statuses(store, consult_id).get(consent_type)
        _check_consent_move(consult_id, consent_type, current, status)
        cursor = store.connection.execute(
            "INSERT INTO tele_consents (consult_id, owner_id, consent_type, status,"
            " recorded_by, recorded_at, method, notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                consult_id,
                consult["owner_id"],
                consent_type,
                status,
                actor,
                stamp,
                method,
                clean_notes,
            ),
        )
        consent_id = int(cursor.lastrowid or 0)
        refresh_consent_state(store, consult)
        store.audit(
            actor,
            "consent",
            "tele_consult",
            consult_id,
            f"{consent_type} {status} ({method})",
            now_iso(),
        )
    row = fetch_row(
        store,
        _CONSENT_SELECT + " WHERE c.id = ?",
        (consent_id,),
        missing=f"tele consent {consent_id} does not exist",
    )
    result = row_dict(row)
    result["current"] = True
    result["consult_status"] = get_tele_consult(store, consult_id)["status"]
    return result


def list_consents(store: Store, consult_id: int) -> list[dict[str, Any]]:
    """The full consent history, oldest first, latest per type flagged."""
    get_tele_consult(store, consult_id)
    rows = fetch_dicts(
        store, _CONSENT_SELECT + " WHERE c.consult_id = ? ORDER BY c.id", (consult_id,)
    )
    latest_id: dict[str, int] = {}
    for row in rows:
        latest_id[str(row["consent_type"])] = int(row["id"])
    for row in rows:
        row["current"] = latest_id[str(row["consent_type"])] == row["id"]
    return rows


def add_note(store: Store, *, actor: str, consult_id: int, kind: str, body: str) -> dict[str, Any]:
    actor = require_actor(actor)
    require_choice(kind, NOTE_KINDS, field="note kind")
    clean_body = require_text(body, field="body", max_length=2000)
    with store.transaction():
        consult = get_tele_consult(store, consult_id)
        if consult["status"] in ("cancelled", "no_show", "failed"):
            raise InvalidStateError(
                f"tele consult {consult_id} is {consult['status']};" " its timeline is closed"
            )
        if kind != "note" and consult["status"] not in ("in_progress", "completed"):
            raise InvalidStateError(
                f"{kind} belongs to a tele consult under way or completed;"
                f" tele consult {consult_id} is {consult['status']}"
            )
        if kind != "note" and consult["consent_revoked"]:
            raise InvalidStateError(
                f"consent for tele consult {consult_id} stands withdrawn;"
                " wrap up with a plain note, then complete or fail it"
            )
        cursor = store.connection.execute(
            "INSERT INTO tele_notes (consult_id, author, kind, body, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (consult_id, actor, kind, clean_body, now_iso()),
        )
        note_id = int(cursor.lastrowid or 0)
        store.audit(actor, "note", "tele_consult", consult_id, kind, now_iso())
    row = fetch_row(
        store,
        _NOTE_SELECT + " WHERE id = ?",
        (note_id,),
        missing=f"tele note {note_id} does not exist",
    )
    return row_dict(row)


def list_notes(store: Store, consult_id: int) -> list[dict[str, Any]]:
    get_tele_consult(store, consult_id)
    return fetch_dicts(store, _NOTE_SELECT + " WHERE consult_id = ? ORDER BY id", (consult_id,))
