"""CLI surface for pharmacy dispensing; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_dispatch import (
    Spec,
    add_animal_argument,
    add_as_of_argument,
    add_date_argument,
    add_group,
    add_id_verbs,
    add_instant_argument,
    add_limit_argument,
    add_period_arguments,
    add_status_argument,
    table_handler,
)
from vetora.pharmacy import (
    EFFECTIVE_STATUSES,
    cancel_prescription,
    create_prescription,
    list_prescriptions,
)
from vetora.pharmacy_dispensing import (
    dispense_prescription,
    dispensing_label,
    list_dispensing_events,
)
from vetora.pharmacy_refills import (
    REFILL_CHANNELS,
    REFILL_STATUSES,
    decide_refill_request,
    list_refill_requests,
    request_refill,
)
from vetora.pharmacy_reporting import (
    branch_summary,
    medicine_summary,
    prescriber_summary,
    prescription_detail,
    refill_due,
)


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    pharmacy = add_group(commands, "pharmacy", "prescriptions, dispensing and refills")
    prescribe = pharmacy.add_parser("prescribe", help="prescribe a medicine for an animal")
    add_animal_argument(prescribe, required=True)
    prescribe.add_argument("--prescriber-id", type=int, required=True, help="veterinarian staff id")
    prescribe.add_argument("--sku", required=True, help="medicine sku")
    prescribe.add_argument("--dose-instructions", required=True)
    prescribe.add_argument("--quantity", type=int, required=True, help="quantity per fill")
    prescribe.add_argument("--repeats", type=int, default=0, help="repeats authorised (0-12)")
    prescribe.add_argument("--quantity-per-day", type=int, help="units per day, for refill-due")
    prescribe.add_argument("--branch", help="branch code (default: prescriber's home branch)")
    prescribe.add_argument("--schedule-id", type=int, help="chronic medication schedule to link")
    add_instant_argument(prescribe, "--issued-at")
    add_date_argument(prescribe, "--expires-on", required=True)
    prescribe.add_argument("--warnings")
    prescribe.add_argument("--notes")

    listing = pharmacy.add_parser("list", help="list prescriptions, newest first")
    add_animal_argument(listing)
    listing.add_argument("--branch", help="branch code")
    listing.add_argument("--sku", help="medicine sku")
    listing.add_argument("--prescriber-id", type=int)
    add_status_argument(listing, EFFECTIVE_STATUSES)
    add_limit_argument(listing)

    verbs = add_id_verbs(
        pharmacy,
        ("show", "cancel", "dispense", "refill-request"),
        id_dest="prescription_id",
        noun="prescription",
    )
    verbs["cancel"].add_argument("--reason", required=True)
    add_instant_argument(verbs["cancel"], "--cancelled-at")
    dispense = verbs["dispense"]
    dispense.add_argument("--dispensed-by", type=int, required=True, help="staff id")
    dispense.add_argument("--quantity", type=int, help="default: the quantity prescribed")
    add_instant_argument(dispense, "--dispensed-at")
    dispense.add_argument("--witness", help="required for controlled medicines")
    dispense.add_argument(
        "--label-printed",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="record whether the label was printed (default: printed)",
    )
    dispense.add_argument("--refill-request-id", type=int)
    dispense.add_argument("--notes")
    request = verbs["refill-request"]
    request.add_argument("--requested-by", required=True, help="who asked, e.g. the owner")
    request.add_argument("--channel", choices=REFILL_CHANNELS, required=True)
    add_instant_argument(request, "--requested-at")
    request.add_argument("--quantity", type=int, help="quantity requested")
    request.add_argument("--notes")

    events = pharmacy.add_parser("events", help="list dispensing events, newest first")
    events.add_argument("--prescription-id", type=int)
    add_animal_argument(events)
    events.add_argument("--branch", help="branch code")
    events.add_argument("--sku", help="medicine sku")
    add_limit_argument(events)

    label = pharmacy.add_parser("label", help="regenerate a dispensing label")
    label.add_argument("event_id", type=int)

    refills = pharmacy.add_parser("refill-list", help="list refill requests, oldest first")
    refills.add_argument("--prescription-id", type=int)
    add_status_argument(refills, REFILL_STATUSES)
    add_limit_argument(refills)

    decide = add_id_verbs(
        pharmacy,
        ("refill-approve", "refill-refuse"),
        id_dest="refill_request_id",
        noun="refill request",
    )
    for parser in decide.values():
        parser.add_argument("--decided-by", type=int, required=True, help="veterinarian staff id")
        add_instant_argument(parser, "--decided-at")
        parser.add_argument("--reason")

    due = pharmacy.add_parser("refill-due", help="prescriptions running out soon")
    add_as_of_argument(due)
    due.add_argument("--within-days", type=int, default=7)
    due.add_argument("--branch", help="branch code")
    add_limit_argument(due)

    for name, help_text in (
        ("branch-summary", "prescriptions and fills per branch"),
        ("medicine-summary", "prescriptions and fills per medicine"),
        ("prescriber-summary", "prescribing per veterinarian"),
    ):
        add_period_arguments(pharmacy.add_parser(name, help=help_text))


_SPECS: dict[tuple[str, str], Spec] = {
    ("pharmacy", "prescribe"): (
        create_prescription,
        (
            "animal_id",
            "prescriber_id",
            "sku",
            "dose_instructions",
            "quantity",
            "repeats",
            "quantity_per_day",
            "branch",
            "schedule_id",
            "issued_at",
            "expires_on",
            "warnings",
            "notes",
        ),
        True,
    ),
    ("pharmacy", "list"): (
        list_prescriptions,
        ("animal_id", "branch", "sku", "prescriber_id", "status", "limit"),
        False,
    ),
    ("pharmacy", "show"): (prescription_detail, ("prescription_id",), False),
    ("pharmacy", "cancel"): (
        cancel_prescription,
        ("prescription_id", "reason", "cancelled_at"),
        True,
    ),
    ("pharmacy", "dispense"): (
        dispense_prescription,
        (
            "prescription_id",
            "dispensed_by",
            "quantity",
            "dispensed_at",
            "witness",
            "label_printed",
            "refill_request_id",
            "notes",
        ),
        True,
    ),
    ("pharmacy", "events"): (
        list_dispensing_events,
        ("prescription_id", "animal_id", "branch", "sku", "limit"),
        False,
    ),
    ("pharmacy", "label"): (dispensing_label, ("event_id",), False),
    ("pharmacy", "refill-request"): (
        request_refill,
        ("prescription_id", "requested_by", "channel", "requested_at", "quantity", "notes"),
        True,
    ),
    ("pharmacy", "refill-list"): (
        list_refill_requests,
        ("prescription_id", "status", "limit"),
        False,
    ),
    ("pharmacy", "refill-approve"): (
        decide_refill_request,
        ("refill_request_id", "decided_by", "decided_at", "reason"),
        True,
        {"new_status": "approved"},
    ),
    ("pharmacy", "refill-refuse"): (
        decide_refill_request,
        ("refill_request_id", "decided_by", "decided_at", "reason"),
        True,
        {"new_status": "refused"},
    ),
    ("pharmacy", "refill-due"): (refill_due, ("as_of", "within_days", "branch", "limit"), False),
    ("pharmacy", "branch-summary"): (branch_summary, ("from_date", "to_date"), False),
    ("pharmacy", "medicine-summary"): (medicine_summary, ("from_date", "to_date"), False),
    ("pharmacy", "prescriber-summary"): (prescriber_summary, ("from_date", "to_date"), False),
}

_RENAMES = {
    ("pharmacy", "prescribe"): {
        "quantity": "quantity_prescribed",
        "repeats": "repeats_authorised",
    },
    ("pharmacy", "refill-request"): {"quantity": "quantity_requested"},
}

handle = table_handler(_SPECS, _RENAMES)
