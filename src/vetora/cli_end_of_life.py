"""CLI surface for end-of-life care; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.body_care import (
    ARRANGEMENT_TYPES,
    ASHES_RETURN_METHODS,
    STATUSES,
    arrange_body_care,
    get_body_care,
    list_body_care,
    transition_body_care,
)
from vetora.cli_dispatch import (
    Spec,
    add_animal_argument,
    add_as_of_argument,
    add_group,
    add_instant_argument,
    add_limit_argument,
    add_period_arguments,
    add_status_argument,
    table_handler,
    transition_specs,
)
from vetora.communications import CHANNELS
from vetora.condolences import condolence_due, list_condolences, record_condolence
from vetora.death import MANNERS, get_death_record, list_death_records, record_death
from vetora.end_of_life import (
    REASON_CATEGORIES,
    get_euthanasia_record,
    list_euthanasia_records,
    record_euthanasia,
)
from vetora.end_of_life_reporting import (
    ashes_overdue,
    branch_summary,
    collection_overdue,
    death_summary,
    future_bookings,
    provider_summary,
)

# Verb -> (status it sets, extra arguments beyond the arrangement id).
_TRANSITION_VERBS: dict[str, tuple[str, tuple[str, ...]]] = {
    "collect": ("collected_by_provider", ("at",)),
    "cremate": ("cremated", ("at",)),
    "return-ashes": ("ashes_returned", ("ashes_return_method", "ashes_returned_to", "at")),
    "complete": ("completed", ("at",)),
}


def _add_overdue_arguments(parser: argparse.ArgumentParser, *, default_days: int) -> None:
    add_as_of_argument(parser)
    parser.add_argument(
        "--days", type=int, default=default_days, help=f"window in days (default {default_days})"
    )
    add_limit_argument(parser)


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    euthanasia = add_group(commands, "euthanasia", "euthanasia with client consent")
    record = euthanasia.add_parser("record", help="record a euthanasia with client consent")
    add_animal_argument(record, required=True)
    record.add_argument("--attending-staff-id", type=int, required=True, help="attending vet id")
    record.add_argument("--consent-reference", required=True, help="signed consent reference")
    record.add_argument("--consent-recorded-by", type=int, required=True, help="staff id")
    add_instant_argument(record, "--consent-at", required=True)
    add_instant_argument(record, "--performed-at", required=True)
    record.add_argument("--reason-category", choices=REASON_CATEGORIES, required=True)
    record.add_argument("--branch", help="branch code (default: attending vet's home branch)")
    record.add_argument("--reason-notes")
    record.add_argument("--method-notes", help="method/agent notes")
    record.add_argument("--witness-staff-id", type=int, help="staff witness id")
    record.add_argument("--owner-present", action="store_true", help="owner was present")
    listing = euthanasia.add_parser("list", help="list euthanasia records, performed first")
    add_animal_argument(listing)
    listing.add_argument("--owner-id", type=int)
    listing.add_argument("--branch", help="branch code")
    listing.add_argument("--reason-category", choices=REASON_CATEGORIES)
    add_limit_argument(listing)
    show = euthanasia.add_parser("show", help="show one euthanasia record")
    show.add_argument("record_id", type=int)
    summary = euthanasia.add_parser("branch-summary", help="deaths and aftercare per branch")
    add_period_arguments(summary)

    death = add_group(commands, "death", "general death records, every manner")
    death_record = death.add_parser("record", help="record a death (not euthanasia)")
    add_animal_argument(death_record, required=True)
    death_record.add_argument("--manner", choices=MANNERS, required=True)
    add_instant_argument(death_record, "--died-at", required=True)
    death_record.add_argument("--recorded-by", type=int, required=True, help="staff id")
    death_record.add_argument("--branch", help="branch code (default: recorder's home branch)")
    death_record.add_argument("--cause", help="cause of death, when known")
    death_record.add_argument("--notes")
    death_record.add_argument(
        "--admission-id", type=int, help="admission the animal died during (inpatient)"
    )
    death_list = death.add_parser("list", help="list death records, died first")
    add_animal_argument(death_list)
    death_list.add_argument("--owner-id", type=int)
    death_list.add_argument("--branch", help="branch code")
    death_list.add_argument("--manner", choices=MANNERS)
    add_period_arguments(death_list)
    add_limit_argument(death_list)
    death_show = death.add_parser("show", help="show one death record")
    death_show.add_argument("record_id", type=int)
    death_summary_parser = death.add_parser(
        "summary", help="deaths per branch and manner, zeroes included"
    )
    add_period_arguments(death_summary_parser)
    future = death.add_parser(
        "future-bookings", help="open bookings still ahead for deceased animals"
    )
    add_animal_argument(future)
    add_instant_argument(future, "--as-of")
    add_limit_argument(future)

    body_care = add_group(commands, "body-care", "cremation, burial and collection arrangements")
    arrange = body_care.add_parser("arrange", help="arrange body care after a death")
    arrange.add_argument("--record-id", type=int, required=True, help="death record id")
    arrange.add_argument(
        "--type", choices=ARRANGEMENT_TYPES, required=True, dest="arrangement_type"
    )
    arrange.add_argument("--provider-name", help="crematorium or other provider")
    add_instant_argument(arrange, "--arranged-at")
    arrange.add_argument("--paw-print", action="store_true", help="paw print requested")
    arrange.add_argument("--keepsake", action="store_true", help="keepsake requested")
    arrange.add_argument("--keepsake-description")
    arrange.add_argument("--fee", help="quoted fee, e.g. 180.00")
    arrange.add_argument("--notes")
    care_list = body_care.add_parser("list", help="list body care arrangements, arranged first")
    care_list.add_argument("--record-id", type=int, help="death record id")
    care_list.add_argument("--branch", help="branch code")
    care_list.add_argument("--type", choices=ARRANGEMENT_TYPES, dest="arrangement_type")
    add_status_argument(care_list, STATUSES)
    care_list.add_argument("--provider-name")
    add_limit_argument(care_list)
    care_show = body_care.add_parser("show", help="show one body care arrangement")
    care_show.add_argument("arrangement_id", type=int)
    for verb in _TRANSITION_VERBS:
        step = body_care.add_parser(verb, help=f"{verb} a body care arrangement")
        step.add_argument("arrangement_id", type=int)
        if verb == "return-ashes":
            step.add_argument("--ashes-return-method", choices=ASHES_RETURN_METHODS)
            step.add_argument("--ashes-returned-to", help="who received the ashes")
        add_instant_argument(step, "--at")
    collection = body_care.add_parser(
        "collection-overdue", help="bodies still awaiting collection past the window"
    )
    _add_overdue_arguments(collection, default_days=3)
    ashes = body_care.add_parser(
        "ashes-overdue", help="individual ashes cremated but unreturned past the window"
    )
    _add_overdue_arguments(ashes, default_days=14)
    providers = body_care.add_parser("provider-summary", help="arrangements per provider")
    add_period_arguments(providers)

    condolence = add_group(commands, "condolence", "condolence communications after a death")
    send = condolence.add_parser("record", help="record a condolence sent to the client")
    send.add_argument("--record-id", type=int, required=True, help="death record id")
    send.add_argument("--channel", choices=CHANNELS, required=True)
    send.add_argument("--sent-by", type=int, required=True, help="staff id")
    add_instant_argument(send, "--sent-at")
    send.add_argument("--template-ref", help="condolence template reference")
    send.add_argument("--notes")
    sent_list = condolence.add_parser("list", help="list condolences sent, sent first")
    sent_list.add_argument("--record-id", type=int, help="death record id")
    sent_list.add_argument("--owner-id", type=int)
    sent_list.add_argument("--channel", choices=CHANNELS)
    add_limit_argument(sent_list)
    due = condolence.add_parser("due", help="deaths still owed a condolence past the deadline")
    add_as_of_argument(due)
    due.add_argument("--within-days", type=int, default=7, help="deadline in days (default 7)")
    add_limit_argument(due)


_SPECS: dict[tuple[str, str], Spec] = {
    ("euthanasia", "record"): (
        record_euthanasia,
        (
            "animal_id",
            "attending_staff_id",
            "consent_reference",
            "consent_recorded_by",
            "consent_at",
            "performed_at",
            "reason_category",
            "branch",
            "reason_notes",
            "method_notes",
            "witness_staff_id",
            "owner_present",
        ),
        True,
    ),
    ("euthanasia", "list"): (
        list_euthanasia_records,
        ("animal_id", "owner_id", "branch", "reason_category", "limit"),
        False,
    ),
    ("euthanasia", "show"): (get_euthanasia_record, ("record_id",), False),
    ("euthanasia", "branch-summary"): (branch_summary, ("from_date", "to_date"), False),
    ("death", "record"): (
        record_death,
        (
            "animal_id",
            "manner",
            "died_at",
            "recorded_by",
            "branch",
            "cause",
            "notes",
            "admission_id",
        ),
        True,
    ),
    ("death", "list"): (
        list_death_records,
        ("animal_id", "owner_id", "branch", "manner", "from_date", "to_date", "limit"),
        False,
    ),
    ("death", "show"): (get_death_record, ("record_id",), False),
    ("death", "summary"): (death_summary, ("from_date", "to_date"), False),
    ("death", "future-bookings"): (future_bookings, ("animal_id", "as_of", "limit"), False),
    ("body-care", "arrange"): (
        arrange_body_care,
        (
            "record_id",
            "arrangement_type",
            "provider_name",
            "arranged_at",
            "paw_print",
            "keepsake",
            "keepsake_description",
            "fee",
            "notes",
        ),
        True,
    ),
    ("body-care", "list"): (
        list_body_care,
        ("record_id", "branch", "arrangement_type", "status", "provider_name", "limit"),
        False,
    ),
    ("body-care", "show"): (get_body_care, ("arrangement_id",), False),
    **transition_specs("body-care", _TRANSITION_VERBS, transition_body_care, "arrangement_id"),
    ("body-care", "collection-overdue"): (collection_overdue, ("as_of", "days", "limit"), False),
    ("body-care", "ashes-overdue"): (ashes_overdue, ("as_of", "days", "limit"), False),
    ("body-care", "provider-summary"): (provider_summary, ("from_date", "to_date"), False),
    ("condolence", "record"): (
        record_condolence,
        ("record_id", "channel", "sent_by", "sent_at", "template_ref", "notes"),
        True,
    ),
    ("condolence", "list"): (
        list_condolences,
        ("record_id", "owner_id", "channel", "limit"),
        False,
    ),
    ("condolence", "due"): (condolence_due, ("as_of", "within_days", "limit"), False),
}

# The record flag names the death record every aftercare row hangs
# off; the paw-print/keepsake flags are requests on the record.
_RENAMES = {
    "record_id": "death_record_id",
    "paw_print": "paw_print_requested",
    "keepsake": "keepsake_requested",
}

handle = table_handler(_SPECS, extra_renames=_RENAMES)
