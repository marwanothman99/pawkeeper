"""The client communications log: queue, record, deliver, report.

Outbound messages queue only when ``can_contact`` allows them; in
quiet hours they queue with ``scheduled_after`` at the window's end
and marking one sent earlier refuses. A blocked purpose refuses at
queue time with the decision's reason. Inbound messages are always
recorded and land as ``received``. Delivery moves
``queued -> sent -> delivered``, ``failed`` always with a reason.
Vetora records messages, it does not send them.
"""

from __future__ import annotations

from typing import Any

from vetora.common import audit_status, fetch_dict, fetch_dicts, now_iso, require_transition
from vetora.communication_consent import can_contact
from vetora.communications import CHANNELS, PURPOSES
from vetora.errors import InvalidStateError, ValidationError
from vetora.registry import get_animal, get_owner
from vetora.store import Store
from vetora.validation import (
    format_instant,
    optional_text,
    parse_instant,
    require_actor,
    require_choice,
    require_limit,
    require_positive_id,
    require_text,
)

DIRECTIONS = ("outbound", "inbound")
STATUSES = ("queued", "sent", "delivered", "failed", "received")
_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "queued": ("sent", "failed"),
    "sent": ("delivered", "failed"),
    "delivered": (),
    "failed": (),
    "received": (),
}
SELECT = (
    "SELECT m.id, m.owner_id, o.full_name AS owner_name, m.animal_id,"
    " a.name AS animal_name, m.channel, m.direction, m.purpose, m.subject,"
    " m.body, m.status, m.related_entity, m.related_id, m.created_by,"
    " m.created_at, m.scheduled_after, m.sent_at, m.delivered_at, m.failure_reason"
    " FROM communications m JOIN owners o ON o.id = m.owner_id"
    " LEFT JOIN animals a ON a.id = m.animal_id"
)


def _clean_message(
    store: Store,
    *,
    owner_id: int,
    animal_id: int | None,
    channel: str,
    purpose: str,
    subject: str | None,
    body: str,
    related_entity: str | None,
    related_id: int | None,
) -> tuple[str | None, str, str | None]:
    require_choice(channel, CHANNELS, field="channel")
    require_choice(purpose, PURPOSES, field="purpose")
    clean_subject = optional_text(subject, field="subject", max_length=200)
    clean_body = require_text(body, field="body", max_length=4000)
    clean_entity = optional_text(related_entity, field="related entity", max_length=80)
    if (clean_entity is None) != (related_id is None):
        raise ValidationError("related entity and related id come together or not at all")
    if related_id is not None:
        require_positive_id(related_id, field="related id")
    get_owner(store, owner_id)
    if animal_id is not None:
        animal = get_animal(store, animal_id)
        if animal["owner_id"] != owner_id:
            raise ValidationError(
                f"animal {animal_id} belongs to owner {animal['owner_id']}, not {owner_id}"
            )
    return clean_subject, clean_body, clean_entity


def _create(
    store: Store, *, actor: str, direction: str, status: str, gated: bool, **fields: Any
) -> dict[str, Any]:
    """The queue/record-inbound shape; only outbound is consent-gated."""
    actor = require_actor(actor)
    at = fields.pop("at", None)
    stamp = format_instant(parse_instant(at, field="at")) if at is not None else now_iso()
    with store.transaction():
        subject, body, entity = _clean_message(
            store,
            owner_id=fields["owner_id"],
            animal_id=fields.get("animal_id"),
            channel=fields["channel"],
            purpose=fields["purpose"],
            subject=fields.get("subject"),
            body=fields["body"],
            related_entity=fields.get("related_entity"),
            related_id=fields.get("related_id"),
        )
        scheduled_after = None
        if gated:
            decision = can_contact(
                store,
                owner_id=fields["owner_id"],
                purpose=fields["purpose"],
                channel=fields["channel"],
                at=stamp,
            )
            if not decision["allowed"]:
                raise InvalidStateError(
                    f"cannot contact owner {fields['owner_id']} for {fields['purpose']}"
                    f" by {fields['channel']}: {decision['reason']}"
                )
            scheduled_after = decision["scheduled_after"]
        cursor = store.connection.execute(
            "INSERT INTO communications (owner_id, animal_id, channel, direction, purpose,"
            " subject, body, status, related_entity, related_id, created_by, created_at,"
            " scheduled_after) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                fields["owner_id"],
                fields.get("animal_id"),
                fields["channel"],
                direction,
                fields["purpose"],
                subject,
                body,
                status,
                entity,
                fields.get("related_id"),
                actor,
                stamp,
                scheduled_after,
            ),
        )
        message_id = int(cursor.lastrowid or 0)
        store.audit(
            actor, direction, "communication", message_id, f"{fields['purpose']}:{status}", stamp
        )
    return get_communication(store, message_id)


def queue_communication(store: Store, **fields: Any) -> dict[str, Any]:
    """Queue an outbound message, refusing when consent blocks it.

    Keyword fields: actor, owner_id, channel, purpose, body, and
    optionally animal_id, subject, related_entity, related_id, at.
    """
    return _create(store, direction="outbound", status="queued", gated=True, **fields)


def record_inbound_communication(store: Store, **fields: Any) -> dict[str, Any]:
    """Record an inbound message; always allowed, lands ``received``.

    Takes the same keyword fields as :func:`queue_communication`.
    """
    return _create(store, direction="inbound", status="received", gated=False, **fields)


def get_communication(store: Store, communication_id: int) -> dict[str, Any]:
    require_positive_id(communication_id, field="communication id")
    return fetch_dict(
        store,
        SELECT + " WHERE m.id = ?",
        (communication_id,),
        missing=f"communication {communication_id} does not exist",
    )


def list_communications(
    store: Store,
    *,
    owner_id: int | None = None,
    animal_id: int | None = None,
    channel: str | None = None,
    direction: str | None = None,
    purpose: str | None = None,
    status: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    require_choice(channel, CHANNELS, field="channel")
    require_choice(direction, DIRECTIONS, field="direction")
    require_choice(purpose, PURPOSES, field="purpose")
    require_choice(status, STATUSES, field="status")
    require_limit(limit)
    return fetch_dicts(
        store,
        SELECT + " WHERE (:owner IS NULL OR m.owner_id = :owner)"
        " AND (:animal IS NULL OR m.animal_id = :animal)"
        " AND (:channel IS NULL OR m.channel = :channel)"
        " AND (:direction IS NULL OR m.direction = :direction)"
        " AND (:purpose IS NULL OR m.purpose = :purpose)"
        " AND (:status IS NULL OR m.status = :status)"
        " ORDER BY m.id DESC LIMIT :limit",
        {
            "owner": owner_id,
            "animal": animal_id,
            "channel": channel,
            "direction": direction,
            "purpose": purpose,
            "status": status,
            "limit": limit,
        },
    )


def _move(
    store: Store,
    *,
    actor: str,
    communication_id: int,
    new_status: str,
    at: str | None,
    failure_reason: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    clean_failure = optional_text(failure_reason, field="failure reason", max_length=500)
    if new_status == "failed" and clean_failure is None:
        raise ValidationError("marking a communication failed requires a failure reason")
    if new_status != "failed" and clean_failure is not None:
        raise ValidationError("a failure reason belongs only to a failed communication")
    stamp = format_instant(parse_instant(at, field="at")) if at is not None else now_iso()
    with store.transaction():
        message = get_communication(store, communication_id)
        require_transition(
            _TRANSITIONS,
            label=f"communication {communication_id}",
            current=str(message["status"]),
            new_status=new_status,
        )
        if stamp < str(message["created_at"]):
            raise ValidationError("status time must not be before the communication was created")
        if (
            new_status == "sent"
            and message["scheduled_after"] is not None
            and stamp < str(message["scheduled_after"])
        ):
            raise InvalidStateError(
                f"communication {communication_id} is in quiet hours until"
                f" {message['scheduled_after']}; it cannot be sent before then"
            )
        if new_status == "delivered" and stamp < str(message["sent_at"]):
            raise ValidationError("delivered at must not be before the communication was sent")
        store.connection.execute(
            "UPDATE communications SET status = ?,"
            " sent_at = CASE WHEN ? = 'sent' THEN ? ELSE sent_at END,"
            " delivered_at = CASE WHEN ? = 'delivered' THEN ? ELSE delivered_at END,"
            " failure_reason = CASE WHEN ? = 'failed' THEN ? ELSE failure_reason END"
            " WHERE id = ?",
            (
                new_status,
                new_status,
                stamp,
                new_status,
                stamp,
                new_status,
                clean_failure,
                communication_id,
            ),
        )
        audit_status(
            store,
            actor=actor,
            entity="communication",
            entity_id=communication_id,
            current=str(message["status"]),
            new_status=new_status,
        )
    return get_communication(store, communication_id)


def mark_communication_sent(
    store: Store, *, actor: str, communication_id: int, at: str | None = None
) -> dict[str, Any]:
    return _move(store, actor=actor, communication_id=communication_id, new_status="sent", at=at)


def mark_communication_delivered(
    store: Store, *, actor: str, communication_id: int, at: str | None = None
) -> dict[str, Any]:
    return _move(
        store, actor=actor, communication_id=communication_id, new_status="delivered", at=at
    )


def mark_communication_failed(
    store: Store,
    *,
    actor: str,
    communication_id: int,
    failure_reason: str,
    at: str | None = None,
) -> dict[str, Any]:
    return _move(
        store,
        actor=actor,
        communication_id=communication_id,
        new_status="failed",
        at=at,
        failure_reason=failure_reason,
    )
