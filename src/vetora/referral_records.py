"""Referral documents and notes: the checklist and the timeline.

Documents attach until the referral is final; notes may be added as
an addendum after completion, but not once declined, cancelled or
expired. The send gate that reads the document count lives in
``vetora.referral_lifecycle``.
"""

from __future__ import annotations

from typing import Any

from vetora.common import fetch_dict, fetch_dicts, insert_or_conflict, now_iso
from vetora.errors import InvalidStateError
from vetora.referrals import DOCUMENT_KINDS, FINAL_STATUSES, get_referral
from vetora.store import Store
from vetora.validation import require_actor, require_choice, require_text

_DOCUMENT_SELECT = (
    "SELECT id, referral_id, kind, reference, recorded_by, created_at" " FROM referral_documents"
)
_NOTE_SELECT = "SELECT id, referral_id, author, body, created_at FROM referral_notes"


def _insert_child(
    store: Store,
    *,
    actor: str,
    referral_id: int,
    select: str,
    insert_sql: str,
    params: tuple[Any, ...],
    action: str,
    detail: str,
    closed_statuses: tuple[str, ...],
    closed_what: str,
    noun: str,
    conflict: str | None = None,
) -> dict[str, Any]:
    """The document/note shape: guard the timeline, insert, audit, read back."""
    with store.transaction():
        referral = get_referral(store, referral_id)
        if referral["status"] in closed_statuses:
            raise InvalidStateError(
                f"referral {referral_id} is {referral['status']}; its {closed_what} is closed"
            )
        if conflict is not None:
            child_id = insert_or_conflict(store, insert_sql, params, conflict=conflict)
        else:
            cursor = store.connection.execute(insert_sql, params)
            child_id = int(cursor.lastrowid or 0)
        store.audit(actor, action, "referral", referral_id, detail, now_iso())
    return fetch_dict(
        store,
        select + " WHERE id = ?",
        (child_id,),
        missing=f"referral {noun} {child_id} does not exist",
    )


def add_referral_document(
    store: Store, *, actor: str, referral_id: int, kind: str, reference: str
) -> dict[str, Any]:
    actor = require_actor(actor)
    require_choice(kind, DOCUMENT_KINDS, field="document kind")
    clean_reference = require_text(reference, field="reference", max_length=500)
    return _insert_child(
        store,
        actor=actor,
        referral_id=referral_id,
        select=_DOCUMENT_SELECT,
        insert_sql="INSERT INTO referral_documents (referral_id, kind, reference,"
        " recorded_by, created_at) VALUES (?, ?, ?, ?, ?)",
        params=(referral_id, kind, clean_reference, actor, now_iso()),
        action="document",
        detail=kind,
        closed_statuses=FINAL_STATUSES,
        closed_what="document checklist",
        noun="document",
        conflict=f"referral {referral_id} already has {kind} document {clean_reference!r}",
    )


def add_referral_note(store: Store, *, actor: str, referral_id: int, body: str) -> dict[str, Any]:
    actor = require_actor(actor)
    clean_body = require_text(body, field="body", max_length=2000)
    return _insert_child(
        store,
        actor=actor,
        referral_id=referral_id,
        select=_NOTE_SELECT,
        insert_sql="INSERT INTO referral_notes (referral_id, author, body, created_at)"
        " VALUES (?, ?, ?, ?)",
        params=(referral_id, actor, clean_body, now_iso()),
        action="note",
        detail="",
        closed_statuses=("declined", "cancelled", "expired"),
        closed_what="timeline",
        noun="note",
    )


def _list_children(store: Store, referral_id: int, select: str) -> list[dict[str, Any]]:
    get_referral(store, referral_id)
    return fetch_dicts(store, select + " WHERE referral_id = ? ORDER BY id", (referral_id,))


def list_referral_documents(store: Store, referral_id: int) -> list[dict[str, Any]]:
    return _list_children(store, referral_id, _DOCUMENT_SELECT)


def list_referral_notes(store: Store, referral_id: int) -> list[dict[str, Any]]:
    return _list_children(store, referral_id, _NOTE_SELECT)
