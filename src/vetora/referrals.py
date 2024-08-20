"""Referrals between branches, or out to an external specialist.

A referral is a clinical handover with a paper trail: one animal, the
referring veterinarian at the origin branch, and exactly one
destination - another branch of the network (optionally naming the
receiving veterinarian there) or an external specialist named in
free text, because the outside world is not in the staff table.
Naming both destinations, or neither, refuses; so does referring a
case to the branch it already sits at.

The origin branch defaults to the referring veterinarian's home
branch, and naming a different origin refuses: the referral leaves
from where its author works. A receiving veterinarian must be an
active veterinarian whose home branch is the destination, and an
external referral names no receiving veterinarian at all - there is
nobody in the staff table to name.

Urgency sets the response window. ``expires_on`` defaults at
creation to 2 days out for an emergency, 14 for urgent and 60 for
routine, and may be overridden explicitly with a future date. The
window bounds the wait for a response, not the treatment: the
expire sweep moves ``sent`` referrals past ``expires_on`` to
``expired``, accepting after that date refuses, but an accepted
referral may be scheduled and completed after it. A draft held past
its ``expires_on`` can no longer be sent; cancel and re-refer, so a
stale summary never goes out under a fresh-looking date.

Sending has a document checklist. The clinical summary is required
at creation for every urgency; urgent and emergency referrals also
need at least one attached document (history, lab, imaging, consent
or other) before they can be sent, because the receiving clinician
is being asked to act quickly on somebody else's findings. Routine
referrals may be sent with the summary alone and have documents
attached while they wait.

Segregation of duties: for an internal referral the actor who sent
it cannot accept or decline it - the destination answers for itself.
An external referral is exempt, because the answer arrives from
outside the system and the sending clinic is the only side that can
record it; the exemption is deliberate and documented here rather
than an oversight. Scheduling links a real appointment: same
animal, the receiving veterinarian when one is named, the
destination branch's rooms for an internal referral with no named
receiver, a booked or checked-in appointment starting after the
referral was sent, and no appointment serves two referrals.
Completion requires an outcome and cannot predate the appointment.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import (
    audit_status,
    fetch_dict,
    fetch_dicts,
    insert_or_conflict,
    now_iso,
    require_transition,
)
from vetora.errors import ConflictError, InvalidStateError, ValidationError
from vetora.registry import get_animal, require_active_veterinarian
from vetora.scheduling import get_appointment
from vetora.store import Store
from vetora.validation import (
    format_instant,
    optional_text,
    parse_date,
    parse_instant,
    require_actor,
    require_choice,
    require_limit,
    require_positive_id,
    require_text,
    utc_today,
)

URGENCIES = ("routine", "urgent", "emergency")
STATUSES = (
    "draft",
    "sent",
    "accepted",
    "declined",
    "scheduled",
    "completed",
    "cancelled",
    "expired",
)
FINAL_STATUSES = ("declined", "completed", "cancelled", "expired")
DOCUMENT_KINDS = ("history", "lab", "imaging", "consent", "other")
EXPIRY_DAYS = {"emergency": 2, "urgent": 14, "routine": 60}
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "draft": ("sent", "cancelled"),
    "sent": ("accepted", "declined", "cancelled", "expired"),
    "accepted": ("scheduled", "cancelled"),
    "declined": (),
    "scheduled": ("completed", "cancelled"),
    "completed": (),
    "cancelled": (),
    "expired": (),
}
# Which verb-specific inputs each target status takes; anything else
# supplied refuses rather than being silently dropped.
_INPUTS: dict[str, tuple[str, ...]] = {
    "sent": (),
    "accepted": (),
    "declined": ("reason",),
    "scheduled": ("appointment_id",),
    "completed": ("outcome",),
    "cancelled": ("reason",),
}
_REQUIRED_INPUT = {
    "declined": "reason",
    "scheduled": "appointment_id",
    "completed": "outcome",
    "cancelled": "reason",
}

_SELECT = (
    "SELECT r.id, r.animal_id, a.name AS animal_name, a.owner_id,"
    " r.from_branch_id, fb.code AS from_branch_code,"
    " r.to_branch_id, tb.code AS to_branch_code, r.external_specialist,"
    " r.referring_vet_id, rv.full_name AS referring_vet_name,"
    " r.receiving_vet_id, cv.full_name AS receiving_vet_name,"
    " r.specialty, r.urgency, r.reason, r.clinical_summary, r.status,"
    " r.sent_at, r.sent_by, r.responded_at, r.responded_by,"
    " r.appointment_id, ap.starts_at AS appointment_starts_at,"
    " r.outcome, r.decline_reason, r.cancel_reason,"
    " r.created_by, r.created_at, r.updated_at, r.expires_on,"
    " (SELECT COUNT(*) FROM referral_documents d WHERE d.referral_id = r.id)"
    " AS document_count,"
    " (SELECT COUNT(*) FROM referral_notes n WHERE n.referral_id = r.id) AS note_count"
    " FROM referrals r JOIN animals a ON a.id = r.animal_id"
    " JOIN branches fb ON fb.id = r.from_branch_id"
    " LEFT JOIN branches tb ON tb.id = r.to_branch_id"
    " JOIN staff rv ON rv.id = r.referring_vet_id"
    " LEFT JOIN staff cv ON cv.id = r.receiving_vet_id"
    " LEFT JOIN appointments ap ON ap.id = r.appointment_id"
)
_DOCUMENT_SELECT = (
    "SELECT id, referral_id, kind, reference, recorded_by, created_at" " FROM referral_documents"
)
_NOTE_SELECT = "SELECT id, referral_id, author, body, created_at FROM referral_notes"


def create_referral(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    referring_vet_id: int,
    specialty: str,
    urgency: str,
    reason: str,
    clinical_summary: str,
    from_branch: str | int | None = None,
    to_branch: str | int | None = None,
    external_specialist: str | None = None,
    receiving_vet_id: int | None = None,
    expires_on: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    require_choice(urgency, URGENCIES, field="urgency")
    clean_specialty = require_text(specialty, field="specialty", max_length=120)
    clean_reason = require_text(reason, field="reason", max_length=500)
    summary = require_text(clinical_summary, field="clinical summary", max_length=4000)
    external = optional_text(external_specialist, field="external specialist", max_length=200)
    if (to_branch is None) == (external is None):
        raise ValidationError("name exactly one destination: branch or external specialist")
    if external is not None and receiving_vet_id is not None:
        raise ValidationError("an external referral names no receiving veterinarian")
    expiry = _expiry_date(urgency, expires_on)
    with store.transaction():
        get_animal(store, animal_id)
        referring = require_active_veterinarian(store, referring_vet_id)
        origin = _origin_branch(store, referring, from_branch)
        destination_id = _destination_branch(store, origin, to_branch)
        _check_receiving_vet(store, receiving_vet_id, destination_id)
        stamp = now_iso()
        cursor = store.connection.execute(
            "INSERT INTO referrals (animal_id, from_branch_id, to_branch_id,"
            " external_specialist, referring_vet_id, receiving_vet_id, specialty,"
            " urgency, reason, clinical_summary, status, created_by, created_at,"
            " updated_at, expires_on) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
            " 'draft', ?, ?, ?, ?)",
            (
                animal_id,
                origin["id"],
                destination_id,
                external,
                referring_vet_id,
                receiving_vet_id,
                clean_specialty,
                urgency,
                clean_reason,
                summary,
                actor,
                stamp,
                stamp,
                expiry,
            ),
        )
        referral_id = int(cursor.lastrowid or 0)
        store.audit(actor, "create", "referral", referral_id, clean_specialty, stamp)
    return get_referral(store, referral_id)


def _expiry_date(urgency: str, expires_on: str | None) -> str:
    if expires_on is None:
        return (utc_today() + timedelta(days=EXPIRY_DAYS[urgency])).isoformat()
    chosen = parse_date(expires_on, field="expires on")
    if chosen < utc_today():
        raise ValidationError(f"expires on {expires_on} is in the past")
    return chosen.isoformat()


def _origin_branch(
    store: Store, referring: dict[str, Any], from_branch: str | int | None
) -> dict[str, Any]:
    # No origin named means the referring veterinarian's home branch;
    # naming anywhere else would misstate where the case is leaving.
    origin = resolve_branch(
        store,
        referring["branch_id"] if from_branch is None else from_branch,
        require_active=True,
    )
    if origin["id"] != referring["branch_id"]:
        raise ValidationError(
            f"referring veterinarian {referring['id']} is based at branch"
            f" {referring['branch_code']}, not {origin['code']};"
            " a referral leaves from its author's branch"
        )
    return origin


def _destination_branch(
    store: Store, origin: dict[str, Any], to_branch: str | int | None
) -> int | None:
    if to_branch is None:
        return None
    destination = resolve_branch(store, to_branch, require_active=True)
    if destination["id"] == origin["id"]:
        raise ValidationError(
            f"destination {destination['code']} is the origin branch; refer elsewhere"
        )
    return int(destination["id"])


def _check_receiving_vet(
    store: Store, receiving_vet_id: int | None, destination_id: int | None
) -> None:
    if receiving_vet_id is None:
        return
    receiving = require_active_veterinarian(store, receiving_vet_id)
    if receiving["branch_id"] != destination_id:
        raise ValidationError(
            f"receiving veterinarian {receiving_vet_id} is based at branch"
            f" {receiving['branch_code']}, not the destination branch"
        )


def get_referral(store: Store, referral_id: int) -> dict[str, Any]:
    require_positive_id(referral_id, field="referral id")
    return fetch_dict(
        store,
        _SELECT + " WHERE r.id = ?",
        (referral_id,),
        missing=f"referral {referral_id} does not exist",
    )


def list_referrals(
    store: Store,
    *,
    animal_id: int | None = None,
    status: str | None = None,
    urgency: str | None = None,
    from_branch: str | int | None = None,
    to_branch: str | int | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    require_choice(status, STATUSES, field="status")
    require_choice(urgency, URGENCIES, field="urgency")
    require_limit(limit)
    return fetch_dicts(
        store,
        _SELECT + " WHERE (:animal IS NULL OR r.animal_id = :animal)"
        " AND (:status IS NULL OR r.status = :status)"
        " AND (:urgency IS NULL OR r.urgency = :urgency)"
        " AND (:origin IS NULL OR r.from_branch_id = :origin)"
        " AND (:destination IS NULL OR r.to_branch_id = :destination)"
        " ORDER BY r.id DESC LIMIT :limit",
        {
            "animal": animal_id,
            "status": status,
            "urgency": urgency,
            "origin": branch_filter_id(store, from_branch),
            "destination": branch_filter_id(store, to_branch),
            "limit": limit,
        },
    )


def _check_transition_inputs(
    new_status: str,
    *,
    reason: str | None,
    outcome: str | None,
    appointment_id: int | None,
) -> tuple[str | None, str | None]:
    """Validate the verb-specific inputs as a set; nothing is dropped."""
    supplied = {
        "reason": optional_text(reason, field="reason", max_length=1000),
        "outcome": optional_text(outcome, field="outcome", max_length=2000),
        "appointment_id": appointment_id,
    }
    allowed = _INPUTS[new_status]
    for name, value in supplied.items():
        if value is not None and name not in allowed:
            raise ValidationError(f"{name} does not belong to a referral becoming {new_status}")
    needed = _REQUIRED_INPUT.get(new_status)
    if needed is not None and supplied[needed] is None:
        label = {"reason": "a reason", "outcome": "an outcome", "appointment_id": "an appointment"}[
            needed
        ]
        raise ValidationError(f"a referral becoming {new_status} requires {label}")
    return supplied["reason"], supplied["outcome"]  # type: ignore[return-value]


def transition_referral(
    store: Store,
    *,
    actor: str,
    referral_id: int,
    new_status: str,
    at: str | None = None,
    reason: str | None = None,
    outcome: str | None = None,
    appointment_id: int | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    require_choice(new_status, STATUSES, field="status")
    if new_status in ("draft", "expired"):
        raise ValidationError(f"cannot move a referral to {new_status} directly; expiry is a sweep")
    clean_reason, clean_outcome = _check_transition_inputs(
        new_status, reason=reason, outcome=outcome, appointment_id=appointment_id
    )
    stamp = format_instant(parse_instant(at, field="at")) if at is not None else now_iso()
    with store.transaction():
        referral = get_referral(store, referral_id)
        require_transition(
            TRANSITIONS,
            label=f"referral {referral_id}",
            current=str(referral["status"]),
            new_status=new_status,
        )
        _guard_transition(
            store, referral, new_status, actor=actor, stamp=stamp, appointment_id=appointment_id
        )
        store.connection.execute(
            "UPDATE referrals SET status = ?, updated_at = ?,"
            " sent_at = CASE WHEN ? = 'sent' THEN ? ELSE sent_at END,"
            " sent_by = CASE WHEN ? = 'sent' THEN ? ELSE sent_by END,"
            " responded_at = CASE WHEN ? IN ('accepted', 'declined') THEN ?"
            " ELSE responded_at END,"
            " responded_by = CASE WHEN ? IN ('accepted', 'declined') THEN ?"
            " ELSE responded_by END,"
            " appointment_id = CASE WHEN ? = 'scheduled' THEN ? ELSE appointment_id END,"
            " outcome = CASE WHEN ? = 'completed' THEN ? ELSE outcome END,"
            " decline_reason = CASE WHEN ? = 'declined' THEN ? ELSE decline_reason END,"
            " cancel_reason = CASE WHEN ? = 'cancelled' THEN ? ELSE cancel_reason END"
            " WHERE id = ?",
            (
                new_status,
                stamp,
                new_status,
                stamp,
                new_status,
                actor,
                new_status,
                stamp,
                new_status,
                actor,
                new_status,
                appointment_id,
                new_status,
                clean_outcome,
                new_status,
                clean_reason,
                new_status,
                clean_reason,
                referral_id,
            ),
        )
        _record_status(store, actor, referral_id, str(referral["status"]), new_status)
    return get_referral(store, referral_id)


def _guard_transition(
    store: Store,
    referral: dict[str, Any],
    new_status: str,
    *,
    actor: str,
    stamp: str,
    appointment_id: int | None,
) -> None:
    """The rule each verb carries beyond the state machine itself."""
    if new_status == "sent":
        if stamp[:10] > str(referral["expires_on"]):
            raise InvalidStateError(
                f"referral {referral['id']} expired on {referral['expires_on']}"
                " while still a draft; cancel it and re-refer"
            )
        if referral["urgency"] != "routine" and not referral["document_count"]:
            raise InvalidStateError(
                f"{referral['urgency']} referral {referral['id']} needs at least"
                " one attached document before it can be sent"
            )
    elif new_status in ("accepted", "declined"):
        if stamp < str(referral["sent_at"]):
            raise ValidationError("responded at must not be before the referral was sent")
        if referral["to_branch_id"] is not None and actor == referral["sent_by"]:
            raise InvalidStateError(
                "segregation of duties: the sender cannot answer an internal referral"
            )
        if new_status == "accepted" and stamp[:10] > str(referral["expires_on"]):
            raise InvalidStateError(
                f"referral {referral['id']} expired on {referral['expires_on']};"
                " it can no longer be accepted"
            )
    elif new_status == "scheduled":
        _check_schedule_link(store, referral, int(appointment_id or 0))
    elif new_status == "completed" and stamp < str(referral["appointment_starts_at"]):
        raise ValidationError(
            "completed at must not be before the linked appointment starts"
            f" ({referral['appointment_starts_at']})"
        )


def _check_schedule_link(store: Store, referral: dict[str, Any], appointment_id: int) -> None:
    appointment = get_appointment(store, appointment_id)
    if appointment["animal_id"] != referral["animal_id"]:
        raise ValidationError("appointment is for a different animal than the referral")
    if appointment["status"] not in ("booked", "checked_in"):
        raise InvalidStateError(
            f"appointment {appointment_id} is {appointment['status']}; link a booked one"
        )
    if str(appointment["starts_at"]) <= str(referral["sent_at"]):
        raise ValidationError("the linked appointment must start after the referral was sent")
    if referral["receiving_vet_id"] is not None:
        if appointment["veterinarian_id"] != referral["receiving_vet_id"]:
            raise ValidationError("appointment is not with the referral's receiving veterinarian")
    elif referral["to_branch_id"] is not None and (
        appointment["branch_id"] != referral["to_branch_id"]
    ):
        raise ValidationError(
            f"appointment is at branch {appointment['branch_code']},"
            f" not the destination branch {referral['to_branch_code']}"
        )
    linked = store.connection.execute(
        "SELECT id FROM referrals WHERE appointment_id = ?", (appointment_id,)
    ).fetchone()
    if linked is not None:
        raise ConflictError(f"appointment {appointment_id} already serves referral {linked[0]}")


def _record_status(
    store: Store, actor: str, referral_id: int, current: str, new_status: str
) -> None:
    audit_status(
        store,
        actor=actor,
        entity="referral",
        entity_id=referral_id,
        current=current,
        new_status=new_status,
    )


def expire_referrals(store: Store, *, actor: str, on: str | None = None) -> dict[str, Any]:
    """Sweep sent referrals past their response window into ``expired``.

    Only the awaiting-response state expires: drafts are the sender's
    to cancel, and accepted referrals have had their answer.
    """
    actor = require_actor(actor)
    day = parse_date(on, field="on").isoformat() if on is not None else utc_today().isoformat()
    with store.transaction():
        rows = store.connection.execute(
            "SELECT id FROM referrals WHERE status = 'sent' AND expires_on < ? ORDER BY id",
            (day,),
        ).fetchall()
        ids = [int(row[0]) for row in rows]
        for referral_id in ids:
            store.connection.execute(
                "UPDATE referrals SET status = 'expired', updated_at = ? WHERE id = ?",
                (now_iso(), referral_id),
            )
            _record_status(store, actor, referral_id, "sent", "expired")
    return {"on": day, "expired": len(ids), "referral_ids": ids}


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


def awaiting_referrals(
    store: Store,
    *,
    urgency: str | None = None,
    to_branch: str | int | None = None,
    as_of: str | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    """Sent referrals still awaiting a response, worst first.

    Emergency before urgent before routine, then longest waiting.
    Counts by urgency and by destination cover every match, not just
    the page of referrals returned; a destination is the branch code
    or the external specialist's name. ``overdue`` means the response
    window has passed and the expire sweep has not run yet.
    """
    require_choice(urgency, URGENCIES, field="urgency")
    require_limit(limit)
    day = parse_date(as_of, field="as of") if as_of is not None else utc_today()
    filters = {
        "urgency": urgency,
        "destination": branch_filter_id(store, to_branch),
    }
    where = (
        " WHERE r.status = 'sent'"
        " AND (:urgency IS NULL OR r.urgency = :urgency)"
        " AND (:destination IS NULL OR r.to_branch_id = :destination)"
    )
    by_urgency = {name: 0 for name in URGENCIES}
    overdue_by_urgency = {name: 0 for name in URGENCIES}
    # ``where`` is a closed literal above; only bound parameters vary.
    for row in store.connection.execute(
        "SELECT r.urgency, COUNT(*) AS total,"  # noqa: S608
        " SUM(r.expires_on < :day) AS overdue FROM referrals r" + where + " GROUP BY r.urgency",
        {**filters, "day": day.isoformat()},
    ):
        by_urgency[str(row["urgency"])] = int(row["total"])
        overdue_by_urgency[str(row["urgency"])] = int(row["overdue"] or 0)
    destinations = fetch_dicts(
        store,
        "SELECT COALESCE(tb.code, r.external_specialist) AS destination,"  # noqa: S608
        " COUNT(*) AS referrals, SUM(r.expires_on < :day) AS overdue"
        " FROM referrals r LEFT JOIN branches tb ON tb.id = r.to_branch_id"
        + where
        + " GROUP BY destination ORDER BY referrals DESC, destination",
        {**filters, "day": day.isoformat()},
    )
    rows = fetch_dicts(
        store,
        _SELECT + where + " ORDER BY CASE r.urgency WHEN 'emergency' THEN 0 WHEN 'urgent' THEN 1"
        " ELSE 2 END, r.sent_at, r.id LIMIT :limit",
        {**filters, "limit": limit},
    )
    for row in rows:
        sent_day = parse_date(str(row["sent_at"])[:10], field="sent at")
        row["days_waiting"] = (day - sent_day).days
        row["overdue"] = str(row["expires_on"]) < day.isoformat()
    return {
        "as_of": day.isoformat(),
        "awaiting": sum(by_urgency.values()),
        "overdue": sum(overdue_by_urgency.values()),
        "by_urgency": by_urgency,
        "overdue_by_urgency": overdue_by_urgency,
        "by_destination": destinations,
        "referrals": rows,
    }
