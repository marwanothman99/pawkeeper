"""CLI surface for telemedicine consults; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_dispatch import Spec, add_group, dispatch_table
from vetora.store import Store
from vetora.telemedicine import (
    CHANNELS,
    STATUSES,
    book_tele_consult,
    get_tele_consult,
    list_tele_consults,
)
from vetora.telemedicine_lifecycle import transition_tele_consult
from vetora.telemedicine_records import (
    CONSENT_METHODS,
    CONSENT_STATUSES,
    CONSENT_TYPES,
    NOTE_KINDS,
    add_note,
    list_consents,
    list_notes,
    record_consent,
)

# Verb -> (status it sets, extra arguments beyond the consult id).
_TRANSITION_VERBS: dict[str, tuple[str, tuple[str, ...]]] = {
    "start": ("in_progress", ("at", "meeting_ref")),
    "complete": ("completed", ("outcome", "follow_up_required", "at")),
    "cancel": ("cancelled", ("reason", "at")),
    "no-show": ("no_show", ("reason", "at")),
    "fail": ("failed", ("reason", "at")),
}


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    consult = add_group(commands, "tele-consult", "telemedicine consultations")
    book = consult.add_parser("book", help="book a tele consult for an animal")
    book.add_argument("--animal-id", type=int, required=True)
    book.add_argument("--veterinarian-id", type=int, required=True)
    book.add_argument("--channel", choices=CHANNELS, required=True)
    book.add_argument("--starts-at", required=True, help="ISO-8601 with timezone")
    book.add_argument("--duration-minutes", type=int, required=True)
    book.add_argument("--reason", required=True)
    book.add_argument("--branch", help="branch code the consult sits on")
    book.add_argument("--meeting-ref", help="meeting link or reference")
    book.add_argument(
        "--recording",
        action="store_true",
        dest="recording_requested",
        help="recording is planned, so recording consent gates the start",
    )
    listing = consult.add_parser("list", help="list tele consults")
    listing.add_argument("--animal-id", type=int)
    listing.add_argument("--veterinarian-id", type=int)
    listing.add_argument("--status", choices=STATUSES)
    listing.add_argument("--channel", choices=CHANNELS)
    listing.add_argument("--branch", help="branch code")
    listing.add_argument("--limit", type=int, default=200)
    show = consult.add_parser("show", help="show one tele consult")
    show.add_argument("consult_id", type=int)
    consent = consult.add_parser("consent", help="record an owner consent decision")
    consent.add_argument("consult_id", type=int)
    consent.add_argument("--type", choices=CONSENT_TYPES, required=True, dest="consent_type")
    consent.add_argument("--status", choices=CONSENT_STATUSES, required=True)
    consent.add_argument("--method", choices=CONSENT_METHODS, required=True)
    consent.add_argument("--owner-id", type=int, help="must be the animal's owner")
    consent.add_argument("--notes")
    consent.add_argument("--at", help="ISO-8601 with timezone")
    consents = consult.add_parser("consents", help="list a consult's consent history")
    consents.add_argument("consult_id", type=int)
    for verb, (_status, _extra) in _TRANSITION_VERBS.items():
        step = consult.add_parser(verb, help=f"{verb} a tele consult")
        step.add_argument("consult_id", type=int)
        if verb == "start":
            step.add_argument("--meeting-ref")
        if verb == "complete":
            step.add_argument("--outcome", required=True)
            step.add_argument("--follow-up-required", action="store_true")
        if verb in ("cancel", "no-show", "fail"):
            step.add_argument("--reason", required=verb == "fail")
        step.add_argument("--at", help="ISO-8601 with timezone")
    note = consult.add_parser("note", help="add a note, advice or prescription reference")
    note.add_argument("consult_id", type=int)
    note.add_argument("--kind", choices=NOTE_KINDS, default="note")
    note.add_argument("--body", required=True)
    notes = consult.add_parser("notes", help="list a consult's notes")
    notes.add_argument("consult_id", type=int)


_SPECS: dict[tuple[str, str], Spec] = {
    ("tele-consult", "book"): (
        book_tele_consult,
        (
            "animal_id",
            "veterinarian_id",
            "channel",
            "starts_at",
            "duration_minutes",
            "reason",
            "branch",
            "meeting_ref",
            "recording_requested",
        ),
        True,
    ),
    ("tele-consult", "list"): (
        list_tele_consults,
        ("animal_id", "veterinarian_id", "status", "channel", "branch", "limit"),
        False,
    ),
    ("tele-consult", "show"): (get_tele_consult, ("consult_id",), False),
    ("tele-consult", "consent"): (
        record_consent,
        ("consult_id", "consent_type", "status", "method", "owner_id", "notes", "at"),
        True,
    ),
    ("tele-consult", "consents"): (list_consents, ("consult_id",), False),
    **{
        ("tele-consult", verb): (
            transition_tele_consult,
            ("consult_id", *extra),
            True,
            {"new_status": status},
        )
        for verb, (status, extra) in _TRANSITION_VERBS.items()
    },
    ("tele-consult", "note"): (add_note, ("consult_id", "kind", "body"), True),
    ("tele-consult", "notes"): (list_notes, ("consult_id",), False),
}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    return dispatch_table(store, args, _SPECS)
