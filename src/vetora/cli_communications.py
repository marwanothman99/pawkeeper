"""CLI surface for preferences, consent and communications; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_dispatch import Spec, add_group, dispatch_table
from vetora.communication_consent import (
    CONSENT_METHODS,
    CONSENT_STATUSES,
    can_contact,
    list_communication_consents,
    record_communication_consent,
)
from vetora.communication_log import (
    DIRECTIONS,
    STATUSES,
    get_communication,
    list_communications,
    mark_communication_delivered,
    mark_communication_failed,
    mark_communication_sent,
    queue_communication,
    record_inbound_communication,
)
from vetora.communication_reports import communication_summary, stale_queued_communications
from vetora.communications import (
    CHANNELS,
    PREFERRED_CHANNELS,
    PURPOSES,
    get_owner_preferences,
    set_owner_preferences,
)
from vetora.store import Store

_MESSAGE_FIELDS = (
    "owner_id",
    "animal_id",
    "channel",
    "purpose",
    "subject",
    "body",
    "related_entity",
    "related_id",
    "at",
)


def _message_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--owner-id", type=int, required=True)
    parser.add_argument("--animal-id", type=int)
    parser.add_argument("--channel", choices=CHANNELS, required=True)
    parser.add_argument("--purpose", choices=PURPOSES, required=True)
    parser.add_argument("--subject")
    parser.add_argument("--body", required=True)
    parser.add_argument("--related-entity", help="entity this message is about, e.g. invoice")
    parser.add_argument("--related-id", type=int)
    parser.add_argument("--at", help="ISO-8601 with timezone")


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    preference = add_group(commands, "preference", "owner communication preferences")
    preference.add_parser("show", help="show preferences (defaults when unstated)").add_argument(
        "--owner-id", type=int, required=True
    )
    setting = preference.add_parser("set", help="state or update preferences")
    setting.add_argument("--owner-id", type=int, required=True)
    setting.add_argument("--preferred-channel", choices=PREFERRED_CHANNELS)
    setting.add_argument("--language", help="language tag, e.g. en-GB")
    for flag in ("marketing-opt-in", "appointment-reminders", "lab-notifications"):
        setting.add_argument(f"--{flag}", action=argparse.BooleanOptionalAction, default=None)
    setting.add_argument("--quiet-hours-start", help="HH:MM UTC, overnight allowed")
    setting.add_argument("--quiet-hours-end", help="HH:MM UTC")
    setting.add_argument("--clear-quiet-hours", action="store_true")

    consent = add_group(commands, "consent", "communication consent records")
    record = consent.add_parser("record", help="record a consent position")
    record.add_argument("--owner-id", type=int, required=True)
    record.add_argument("--purpose", choices=PURPOSES, required=True)
    record.add_argument("--status", choices=CONSENT_STATUSES, required=True)
    record.add_argument("--method", choices=CONSENT_METHODS, required=True)
    record.add_argument("--notes")
    record.add_argument("--at", help="ISO-8601 with timezone")
    listing = consent.add_parser("list", help="consent history, latest marked current")
    listing.add_argument("--owner-id", type=int, required=True)
    listing.add_argument("--purpose", choices=PURPOSES)
    check = consent.add_parser("check", help="can this owner be contacted for a purpose?")
    check.add_argument("--owner-id", type=int, required=True)
    check.add_argument("--purpose", choices=PURPOSES, required=True)
    check.add_argument("--channel", choices=PREFERRED_CHANNELS, required=True)
    check.add_argument("--at", help="ISO-8601 with timezone")

    communication = add_group(commands, "communication", "client communications log")
    _message_args(communication.add_parser("queue", help="queue an outbound message"))
    _message_args(
        communication.add_parser("record-inbound", help="record a message from the owner")
    )
    messages = communication.add_parser("list", help="list messages, newest first")
    messages.add_argument("--owner-id", type=int)
    messages.add_argument("--animal-id", type=int)
    messages.add_argument("--channel", choices=CHANNELS)
    messages.add_argument("--direction", choices=DIRECTIONS)
    messages.add_argument("--purpose", choices=PURPOSES)
    messages.add_argument("--status", choices=STATUSES)
    messages.add_argument("--limit", type=int, default=200)
    communication.add_parser("show", help="show one message").add_argument(
        "communication_id", type=int
    )
    for verb in ("mark-sent", "mark-delivered", "mark-failed"):
        step = communication.add_parser(verb, help=f"{verb.replace('-', ' ')} a message")
        step.add_argument("communication_id", type=int)
        if verb == "mark-failed":
            step.add_argument("--failure-reason", required=True)
        step.add_argument("--at", help="ISO-8601 with timezone")
    summary = communication.add_parser("summary", help="counts by purpose and status")
    summary.add_argument("--owner-id", type=int)
    stale = communication.add_parser("stale", help="queued messages nobody sent")
    stale.add_argument("--older-than-hours", type=int, default=48)
    stale.add_argument("--as-of", help="ISO-8601 with timezone")
    stale.add_argument("--limit", type=int, default=200)


_SPECS: dict[tuple[str, str], Spec] = {
    ("preference", "show"): (get_owner_preferences, ("owner_id",), False),
    ("preference", "set"): (
        set_owner_preferences,
        (
            "owner_id",
            "preferred_channel",
            "language",
            "marketing_opt_in",
            "appointment_reminders",
            "lab_notifications",
            "quiet_hours_start",
            "quiet_hours_end",
            "clear_quiet_hours",
        ),
        True,
    ),
    ("consent", "record"): (
        record_communication_consent,
        ("owner_id", "purpose", "status", "method", "notes", "at"),
        True,
    ),
    ("consent", "list"): (list_communication_consents, ("owner_id", "purpose"), False),
    ("consent", "check"): (can_contact, ("owner_id", "purpose", "channel", "at"), False),
    ("communication", "queue"): (queue_communication, _MESSAGE_FIELDS, True),
    ("communication", "record-inbound"): (record_inbound_communication, _MESSAGE_FIELDS, True),
    ("communication", "list"): (
        list_communications,
        ("owner_id", "animal_id", "channel", "direction", "purpose", "status", "limit"),
        False,
    ),
    ("communication", "show"): (get_communication, ("communication_id",), False),
    ("communication", "mark-sent"): (
        mark_communication_sent,
        ("communication_id", "at"),
        True,
    ),
    ("communication", "mark-delivered"): (
        mark_communication_delivered,
        ("communication_id", "at"),
        True,
    ),
    ("communication", "mark-failed"): (
        mark_communication_failed,
        ("communication_id", "failure_reason", "at"),
        True,
    ),
    ("communication", "summary"): (communication_summary, ("owner_id",), False),
    ("communication", "stale"): (
        stale_queued_communications,
        ("older_than_hours", "as_of", "limit"),
        False,
    ),
}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    return dispatch_table(store, args, _SPECS)
