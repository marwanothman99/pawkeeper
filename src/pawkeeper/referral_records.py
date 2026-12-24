"""Referral documents and notes: the checklist and the timeline.

Documents attach until the referral is final; notes may be added as
an addendum after completion, but not once declined, cancelled or
expired. The send gate that reads the document count lives in
``pawkeeper.referral_lifecycle``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from pawkeeper.common import (
    audit_now,
    fetch_result,
    fetch_results,
    insert_or_conflict,
    insert_row,
    now_iso,
)
from pawkeeper.errors import InvalidStateError
from pawkeeper.referrals import DOCUMENT_KINDS, FINAL_STATUSES, get_referral
from pawkeeper.results_referrals import (
    ReferralDocument,
    ReferralNote,
    referral_document_from_row,
    referral_note_from_row,
)
from pawkeeper.store import Store
from pawkeeper.validation import require_actor, require_choice, require_text

_DOCUMENT_SELECT = (
    "SELECT id, referral_id, kind, reference, recorded_by, created_at" " FROM referral_documents"
)
_NOTE_SELECT = "SELECT id, referral_id, author, body, created_at FROM referral_notes"


_Child = TypeVar("_Child")


def _insert_child(
    store: Store,
    *,
    actor: str,
    referral_id: int,
    select: str,
    convert: Callable[[Any], _Child],
    insert_sql: str,
    params: tuple[Any, ...],
    action: str,
    detail: str,
    closed_statuses: tuple[str, ...],
    closed_what: str,
    noun: str,
    conflict: str | None = None,
) -> _Child:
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
            child_id = insert_row(store, insert_sql, params)
        audit_now(store, actor, action, "referral", referral_id, detail)
    return fetch_result(
        store,
        select + " WHERE id = ?",
        (child_id,),
        missing=f"referral {noun} {child_id} does not exist",
        convert=convert,
    )


def add_referral_document(
    store: Store, *, actor: str, referral_id: int, kind: str, reference: str
) -> ReferralDocument:
    actor = require_actor(actor)
    require_choice(kind, DOCUMENT_KINDS, field="document kind")
    clean_reference = require_text(reference, field="reference", max_length=500)
    return _insert_child(
        store,
        actor=actor,
        referral_id=referral_id,
        select=_DOCUMENT_SELECT,
        convert=referral_document_from_row,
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


def add_referral_note(store: Store, *, actor: str, referral_id: int, body: str) -> ReferralNote:
    actor = require_actor(actor)
    clean_body = require_text(body, field="body", max_length=2000)
    return _insert_child(
        store,
        actor=actor,
        referral_id=referral_id,
        select=_NOTE_SELECT,
        convert=referral_note_from_row,
        insert_sql="INSERT INTO referral_notes (referral_id, author, body, created_at)"
        " VALUES (?, ?, ?, ?)",
        params=(referral_id, actor, clean_body, now_iso()),
        action="note",
        detail="",
        closed_statuses=("declined", "cancelled", "expired"),
        closed_what="timeline",
        noun="note",
    )


def _list_children(
    store: Store, referral_id: int, select: str, convert: Callable[[Any], _Child]
) -> list[_Child]:
    get_referral(store, referral_id)
    return fetch_results(
        store, select + " WHERE referral_id = ? ORDER BY id", (referral_id,), convert=convert
    )


def list_referral_documents(store: Store, referral_id: int) -> list[ReferralDocument]:
    return _list_children(store, referral_id, _DOCUMENT_SELECT, referral_document_from_row)


def list_referral_notes(store: Store, referral_id: int) -> list[ReferralNote]:
    return _list_children(store, referral_id, _NOTE_SELECT, referral_note_from_row)
