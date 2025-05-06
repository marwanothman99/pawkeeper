"""CLI surface for referrals; parsing only, rules live in the domain."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_dispatch import (
    Spec,
    add_animal_argument,
    add_group,
    add_instant_argument,
    add_limit_argument,
    add_status_argument,
    dispatch_table,
)
from vetora.referral_lifecycle import expire_referrals, transition_referral
from vetora.referral_records import (
    add_referral_document,
    add_referral_note,
    list_referral_documents,
    list_referral_notes,
)
from vetora.referrals import (
    DOCUMENT_KINDS,
    STATUSES,
    URGENCIES,
    awaiting_referrals,
    create_referral,
    get_referral,
    list_referrals,
)
from vetora.store import Store

# Verb -> (status it sets, extra arguments beyond the referral id).
_TRANSITION_VERBS: dict[str, tuple[str, tuple[str, ...]]] = {
    "send": ("sent", ("at",)),
    "accept": ("accepted", ("at",)),
    "decline": ("declined", ("reason", "at")),
    "schedule": ("scheduled", ("appointment_id", "at")),
    "complete": ("completed", ("outcome", "at")),
    "cancel": ("cancelled", ("reason", "at")),
}
_ID_ONLY = {
    "show": "show one referral",
    "documents": "list attached documents",
    "notes": "list the notes timeline",
}


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    referral = add_group(commands, "referral", "referrals between branches and specialists")
    create = referral.add_parser("create", help="draft a referral for an animal")
    for flag, help_text in (
        ("--animal-id", "animal being referred"),
        ("--referring-vet-id", "veterinarian making the referral"),
        ("--receiving-vet-id", "named veterinarian at the destination branch"),
    ):
        create.add_argument(flag, type=int, required=flag != "--receiving-vet-id", help=help_text)
    create.add_argument("--specialty", required=True, help="specialty being referred to")
    create.add_argument("--urgency", choices=URGENCIES, required=True)
    create.add_argument("--reason", required=True)
    create.add_argument(
        "--clinical-summary", required=True, help="summary the receiving clinician acts on"
    )
    create.add_argument("--from-branch", help="origin branch code (default: referring vet's)")
    create.add_argument("--to-branch", help="destination branch code")
    create.add_argument(
        "--external-specialist", help="external specialist instead of a destination branch"
    )
    create.add_argument("--expires-on", help="response deadline (default by urgency)")
    listing = referral.add_parser("list", help="list referrals, newest first")
    add_animal_argument(listing)
    add_status_argument(listing, STATUSES)
    listing.add_argument("--urgency", choices=URGENCIES)
    listing.add_argument("--from-branch", help="origin branch code")
    listing.add_argument("--to-branch", help="destination branch code")
    add_limit_argument(listing)
    for verb, help_text in _ID_ONLY.items():
        referral.add_parser(verb, help=help_text).add_argument("referral_id", type=int)
    for verb, (_status, _extra) in _TRANSITION_VERBS.items():
        step = referral.add_parser(verb, help=f"{verb} a referral")
        step.add_argument("referral_id", type=int)
        if verb in ("decline", "cancel"):
            step.add_argument("--reason", required=True)
        if verb == "schedule":
            step.add_argument(
                "--appointment-id",
                type=int,
                required=True,
                help="booked appointment at the destination",
            )
        if verb == "complete":
            step.add_argument("--outcome", required=True)
        add_instant_argument(step, "--at")
    expire = referral.add_parser("expire", help="expire sent referrals past their window")
    expire.add_argument("--on", help="sweep date (default today, UTC)")
    document = referral.add_parser("document", help="attach a document to the checklist")
    document.add_argument("referral_id", type=int)
    document.add_argument("--kind", choices=DOCUMENT_KINDS, required=True)
    document.add_argument("--reference", required=True, help="where the document lives")
    note = referral.add_parser("note", help="add a note to the referral timeline")
    note.add_argument("referral_id", type=int)
    note.add_argument("--body", required=True)
    awaiting = referral.add_parser("awaiting", help="sent referrals awaiting a response")
    awaiting.add_argument("--urgency", choices=URGENCIES)
    awaiting.add_argument("--to-branch", help="destination branch code")
    awaiting.add_argument("--as-of", help="report date (default today, UTC)")
    add_limit_argument(awaiting)


_SPECS: dict[tuple[str, str], Spec] = {
    ("referral", "create"): (
        create_referral,
        (
            "animal_id",
            "referring_vet_id",
            "specialty",
            "urgency",
            "reason",
            "clinical_summary",
            "from_branch",
            "to_branch",
            "external_specialist",
            "receiving_vet_id",
            "expires_on",
        ),
        True,
    ),
    ("referral", "list"): (
        list_referrals,
        ("animal_id", "status", "urgency", "from_branch", "to_branch", "limit"),
        False,
    ),
    ("referral", "show"): (get_referral, ("referral_id",), False),
    **{
        ("referral", verb): (
            transition_referral,
            ("referral_id", *extra),
            True,
            {"new_status": status},
        )
        for verb, (status, extra) in _TRANSITION_VERBS.items()
    },
    ("referral", "expire"): (expire_referrals, ("on",), True),
    ("referral", "document"): (add_referral_document, ("referral_id", "kind", "reference"), True),
    ("referral", "documents"): (list_referral_documents, ("referral_id",), False),
    ("referral", "note"): (add_referral_note, ("referral_id", "body"), True),
    ("referral", "notes"): (list_referral_notes, ("referral_id",), False),
    ("referral", "awaiting"): (
        awaiting_referrals,
        ("urgency", "to_branch", "as_of", "limit"),
        False,
    ),
}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    return dispatch_table(store, args, _SPECS)
