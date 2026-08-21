"""Client complaints: intake, SLA lifecycle and ageing reports.

A complaint is received through a channel, categorised, given a
severity and owned by an assignee; the practice owes the client an
acknowledgement within two days and a substantive response within
fourteen, both derived from ``received_at`` at intake and stored
so the overdue lists are set-based. The lifecycle is received ->
acknowledged -> investigating -> responded -> closed, with
escalated reachable from every open state (including responded,
when the client rejects the response) and back to investigating
or responded. Investigating or responding stamps the
acknowledgement if it never happened - the client has plainly
been acknowledged by then. Closing may agree a goodwill gesture;
a closed complaint is immutable, so every verb refuses it.
Feedback surveys live in ``vetora.feedback`` and clinical
incidents in ``vetora.incidents``.
"""

from __future__ import annotations

from datetime import timedelta

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import (
    fetch_filtered,
    insert_created,
    mutation,
    now_iso,
    result_getter,
)
from vetora.errors import ValidationError
from vetora.registry import get_animal, get_owner, require_active_staff
from vetora.results_complaints import (
    Complaint,
    complaint_from_row,
)
from vetora.store import Store
from vetora.validation import (
    format_instant,
    parse_instant,
    past_instant_or_now,
    require_choice,
    require_positive_id,
    require_text,
)

CHANNELS = ("phone", "email", "in_person", "letter", "online", "other")
CATEGORIES = ("clinical", "billing", "communication", "facilities", "other")
SEVERITIES = ("low", "medium", "high", "critical")
STATUSES = ("received", "acknowledged", "investigating", "responded", "closed", "escalated")
ACKNOWLEDGEMENT_SLA_DAYS = 2
RESPONSE_SLA_DAYS = 14
MAX_GOODWILL_CENTS = 10_000_000

TRANSITIONS: dict[str, tuple[str, ...]] = {
    "received": ("acknowledged", "investigating", "responded", "escalated"),
    "acknowledged": ("investigating", "responded", "escalated"),
    "investigating": ("responded", "escalated"),
    "responded": ("closed", "escalated"),
    "escalated": ("investigating", "responded"),
    "closed": (),
}

COMPLAINT_HEAD = (
    "SELECT c.id, c.owner_id, o.full_name AS owner_name, c.animal_id,"
    " a.name AS animal_name, c.branch_id, b.code AS branch_code,"
    " c.received_at, c.channel, c.category, c.severity, c.description,"
    " c.status, c.assigned_to, s.full_name AS assigned_name,"
    " c.acknowledgement_due_at, c.acknowledged_at, c.response_due_at,"
    " c.responded_at, c.escalated_at, c.resolution, c.goodwill_cents,"
    " (SELECT COUNT(*) FROM complaints c2 WHERE c2.owner_id = c.owner_id)"
    " AS owner_complaint_count, c.created_by, c.created_at"
)
COMPLAINT_TAIL = (
    " FROM complaints c JOIN owners o ON o.id = c.owner_id"
    " LEFT JOIN animals a ON a.id = c.animal_id"
    " JOIN branches b ON b.id = c.branch_id"
    " LEFT JOIN staff s ON s.id = c.assigned_to"
)
COMPLAINT_SELECT = COMPLAINT_HEAD + COMPLAINT_TAIL


def require_client_animal(store: Store, owner_id: int, animal_id: int | None) -> None:
    """The client exists, and the named animal is theirs.

    Shared by complaints and feedback: both are a client's record
    optionally about one of their animals, and naming another
    client's animal would put the record on the wrong file.
    """
    require_positive_id(owner_id, field="owner id")
    get_owner(store, owner_id)
    if animal_id is not None:
        require_positive_id(animal_id, field="animal id")
        animal = get_animal(store, animal_id)
        if animal["owner_id"] != owner_id:
            raise ValidationError(
                f"animal {animal_id} belongs to owner {animal['owner_id']}, not owner {owner_id}"
            )


def create_complaint(
    store: Store,
    *,
    actor: str,
    owner_id: int,
    category: str,
    description: str,
    animal_id: int | None = None,
    branch: str | int | None = None,
    channel: str = "phone",
    severity: str = "medium",
    received_at: str | None = None,
    assigned_to: int | None = None,
) -> Complaint:
    """Log a complaint; the SLA due instants derive from receipt."""
    with mutation(store, actor) as actor:
        require_choice(channel, CHANNELS, field="channel")
        require_choice(category, CATEGORIES, field="category")
        require_choice(severity, SEVERITIES, field="severity")
        clean_description = require_text(description, field="description", max_length=2000)
        require_client_animal(store, owner_id, animal_id)
        site = resolve_branch(store, branch)
        if assigned_to is not None:
            require_active_staff(store, assigned_to)
        received = past_instant_or_now(received_at, field="received at")
        moment = parse_instant(received, field="received at")
        complaint_id = insert_created(
            store,
            "INSERT INTO complaints (owner_id, animal_id, branch_id, received_at,"
            " channel, category, severity, description, status, assigned_to,"
            " acknowledgement_due_at, response_due_at, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'received', ?, ?, ?, ?, ?)",
            (
                owner_id,
                animal_id,
                site["id"],
                received,
                channel,
                category,
                severity,
                clean_description,
                assigned_to,
                format_instant(moment + timedelta(days=ACKNOWLEDGEMENT_SLA_DAYS)),
                format_instant(moment + timedelta(days=RESPONSE_SLA_DAYS)),
                actor,
                now_iso(),
            ),
            actor=actor,
            entity="complaint",
            detail=f"{category}/{severity} via {channel}",
        )
    return get_complaint(store, complaint_id)


get_complaint = result_getter(COMPLAINT_SELECT, "c", "complaint", complaint_from_row)


def list_complaints(
    store: Store,
    *,
    owner_id: int | None = None,
    animal_id: int | None = None,
    branch: str | int | None = None,
    status: str | None = None,
    category: str | None = None,
    severity: str | None = None,
    assigned_to: int | None = None,
    limit: int = 200,
) -> list[Complaint]:
    """The complaint queue, oldest receipt first."""
    require_choice(status, STATUSES, field="status")
    require_choice(category, CATEGORIES, field="category")
    require_choice(severity, SEVERITIES, field="severity")
    for value, field in (
        (owner_id, "owner id"),
        (animal_id, "animal id"),
        (assigned_to, "assigned to"),
    ):
        if value is not None:
            require_positive_id(value, field=field)
    return fetch_filtered(
        store,
        COMPLAINT_SELECT,
        {
            "owner_id": ("c.owner_id = :owner_id", owner_id),
            "animal_id": ("c.animal_id = :animal_id", animal_id),
            "branch_id": ("c.branch_id = :branch_id", branch_filter_id(store, branch)),
            "status": ("c.status = :status", status),
            "category": ("c.category = :category", category),
            "severity": ("c.severity = :severity", severity),
            "assigned_to": ("c.assigned_to = :assigned_to", assigned_to),
        },
        order="c.received_at, c.id",
        convert=complaint_from_row,
        limit=limit,
    )
