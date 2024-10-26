"""Referrals between branches, or out to an external specialist.

A referral is a clinical handover with a paper trail: one animal, the
referring veterinarian at the origin branch, and exactly one
destination - another branch (optionally naming the receiving
veterinarian there) or an external specialist in free text. Naming
both destinations, or neither, refuses; so does referring to the
origin branch. The origin defaults to the referring veterinarian's
home branch, and naming a different origin refuses. A receiving
veterinarian must be active and based at the destination; an external
referral names none. Urgency sets the response window (``expires_on``
defaults 2/14/60 days out for emergency/urgent/routine); the window
bounds the wait for a response, not the treatment. Status moves live
in ``vetora.referral_lifecycle``; documents/notes in ``referral_records``.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import fetch_dict, fetch_dicts, now_iso
from vetora.errors import ValidationError
from vetora.registry import get_animal, require_active_veterinarian
from vetora.results import StaffMember
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_date,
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
    store: Store, referring: StaffMember, from_branch: str | int | None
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
