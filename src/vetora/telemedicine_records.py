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

from vetora.common import (
    audit_now,
    fetch_result,
    fetch_results,
    insert_row,
    now_iso,
    require_consent_move,
)
from vetora.errors import InvalidStateError, ValidationError
from vetora.results_telemedicine import (
    RecordedTeleConsent,
    TeleConsent,
    TeleNote,
    tele_consent_from_row,
    tele_note_from_row,
)
from vetora.store import Store
from vetora.telemedicine import (
    TERMINAL_STATUSES,
    get_tele_consult,
    latest_consent_statuses,
    refresh_consent_state,
)
from vetora.validation import (
    instant_or_now,
    optional_text,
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
) -> RecordedTeleConsent:
    actor = require_actor(actor)
    require_choice(consent_type, CONSENT_TYPES, field="consent type")
    require_choice(status, CONSENT_STATUSES, field="consent status")
    require_choice(method, CONSENT_METHODS, field="consent method")
    clean_notes = optional_text(notes, field="notes", max_length=500)
    stamp = instant_or_now(at, field="at")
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
        require_consent_move(f"tele consult {consult_id} {consent_type}", current, status)
        consent_id = insert_row(
            store,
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
        refresh_consent_state(store, consult)
        audit_now(
            store,
            actor,
            "consent",
            "tele_consult",
            consult_id,
            f"{consent_type} {status} ({method})",
        )
    result = fetch_result(
        store,
        _CONSENT_SELECT + " WHERE c.id = ?",
        (consent_id,),
        missing=f"tele consent {consent_id} does not exist",
        convert=tele_consent_from_row,
    )
    return {
        **result,
        "current": True,
        "consult_status": get_tele_consult(store, consult_id)["status"],
    }


def list_consents(store: Store, consult_id: int) -> list[TeleConsent]:
    """The full consent history, oldest first, latest per type flagged."""
    get_tele_consult(store, consult_id)
    rows = fetch_results(
        store,
        _CONSENT_SELECT + " WHERE c.consult_id = ? ORDER BY c.id",
        (consult_id,),
        convert=tele_consent_from_row,
    )
    latest_id = {row["consent_type"]: row["id"] for row in rows}
    for row in rows:
        row["current"] = latest_id[row["consent_type"]] == row["id"]
    return rows


def add_note(store: Store, *, actor: str, consult_id: int, kind: str, body: str) -> TeleNote:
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
        note_id = insert_row(
            store,
            "INSERT INTO tele_notes (consult_id, author, kind, body, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (consult_id, actor, kind, clean_body, now_iso()),
        )
        audit_now(store, actor, "note", "tele_consult", consult_id, kind)
    return fetch_result(
        store,
        _NOTE_SELECT + " WHERE id = ?",
        (note_id,),
        missing=f"tele note {note_id} does not exist",
        convert=tele_note_from_row,
    )


def list_notes(store: Store, consult_id: int) -> list[TeleNote]:
    get_tele_consult(store, consult_id)
    return fetch_results(
        store,
        _NOTE_SELECT + " WHERE consult_id = ? ORDER BY id",
        (consult_id,),
        convert=tele_note_from_row,
    )
