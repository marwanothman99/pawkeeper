"""Condolence communications: the card, call or message after a death.

Condolences are append-only rows against the euthanasia record - a
card and a call both stay on record - sent by a named active staff
member, on a channel the communications domain already knows, at or
after the death and never in the future. The due list is deaths with
no condolence at all whose deadline (``within_days`` after the death,
seven by default) has arrived, oldest first, so a practice can see
exactly which clients are still owed one.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import cast

from vetora.common import audit_now, fetch_limited, insert_row, now_iso, result_getter
from vetora.communications import CHANNELS
from vetora.end_of_life import EUTHANASIA_SELECT, actual_stamp, get_euthanasia_record
from vetora.errors import ValidationError
from vetora.registry import require_active_staff
from vetora.results_end_of_life import (
    Condolence,
    CondolenceDue,
    condolence_from_row,
    euthanasia_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_as_of,
    require_actor,
    require_bounded_int,
    require_choice,
)

MAX_WITHIN_DAYS = 90

CONDOLENCE_SELECT = (
    "SELECT c.id, c.euthanasia_record_id, e.animal_id,"
    " a.name AS animal_name, c.owner_id, o.full_name AS owner_name,"
    " o.email AS owner_email, c.channel, c.template_ref, c.sent_at,"
    " c.sent_by, s.full_name AS sent_by_name, c.notes, c.created_by,"
    " c.created_at FROM condolence_communications c"
    " JOIN euthanasia_records e ON e.id = c.euthanasia_record_id"
    " JOIN animals a ON a.id = e.animal_id"
    " JOIN owners o ON o.id = c.owner_id"
    " JOIN staff s ON s.id = c.sent_by"
)


def record_condolence(
    store: Store,
    *,
    actor: str,
    euthanasia_record_id: int,
    channel: str,
    sent_by: int,
    sent_at: str | None = None,
    template_ref: str | None = None,
    notes: str | None = None,
) -> Condolence:
    actor = require_actor(actor)
    require_choice(channel, CHANNELS, field="channel")
    clean_template = optional_text(template_ref, field="template ref", max_length=120)
    clean_notes = optional_text(notes, field="notes", max_length=1000)
    stamp = actual_stamp(sent_at, field="sent at") if sent_at is not None else now_iso()
    with store.transaction():
        death = get_euthanasia_record(store, euthanasia_record_id)
        require_active_staff(store, sent_by)
        if stamp < death["performed_at"]:
            raise ValidationError("a condolence cannot be sent before the death it marks")
        condolence_id = insert_row(
            store,
            "INSERT INTO condolence_communications (euthanasia_record_id,"
            " owner_id, channel, template_ref, sent_at, sent_by, notes,"
            " created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                euthanasia_record_id,
                death["owner_id"],
                channel,
                clean_template,
                stamp,
                sent_by,
                clean_notes,
                actor,
                now_iso(),
            ),
        )
        audit_now(store, actor, "record", "condolence", condolence_id, channel)
    return get_condolence(store, condolence_id)


get_condolence = result_getter(
    CONDOLENCE_SELECT, "c", "condolence", condolence_from_row, id_field="condolence id"
)


def list_condolences(
    store: Store,
    *,
    euthanasia_record_id: int | None = None,
    owner_id: int | None = None,
    channel: str | None = None,
    limit: int = 200,
) -> list[Condolence]:
    require_choice(channel, CHANNELS, field="channel")
    if euthanasia_record_id is not None:
        get_euthanasia_record(store, euthanasia_record_id)
    return fetch_limited(
        store,
        CONDOLENCE_SELECT + " WHERE (? IS NULL OR c.euthanasia_record_id = ?)"
        " AND (? IS NULL OR c.owner_id = ?)"
        " AND (? IS NULL OR c.channel = ?)"
        " ORDER BY c.sent_at, c.id",
        (
            euthanasia_record_id,
            euthanasia_record_id,
            owner_id,
            owner_id,
            channel,
            channel,
        ),
        condolence_from_row,
        limit,
    )


def condolence_due(
    store: Store,
    *,
    as_of: str | None = None,
    within_days: int = 7,
    limit: int = 200,
) -> list[CondolenceDue]:
    """Deaths with no condolence whose deadline has arrived, oldest first."""
    require_bounded_int(within_days, field="within days", minimum=0, maximum=MAX_WITHIN_DAYS)
    today = parse_as_of(as_of, limit=limit)
    # The deadline is a date: a death on day D is due once D +
    # within_days has arrived, so performed dates up to that bound.
    performed_by = (today - timedelta(days=within_days)).isoformat()
    rows = fetch_limited(
        store,
        EUTHANASIA_SELECT + " WHERE NOT EXISTS (SELECT 1 FROM"
        " condolence_communications c WHERE c.euthanasia_record_id = e.id)"
        " AND substr(e.performed_at, 1, 10) <= ?"
        " ORDER BY e.performed_at, e.id",
        (performed_by,),
        euthanasia_from_row,
        limit,
    )
    due: list[CondolenceDue] = []
    for row in rows:
        deadline = date.fromisoformat(row["performed_at"][:10]) + timedelta(days=within_days)
        due.append(
            cast(
                CondolenceDue,
                {
                    **row,
                    "condolence_due_on": deadline.isoformat(),
                    "days_overdue": (today - deadline).days,
                },
            )
        )
    return due
