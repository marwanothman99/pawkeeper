"""CLI surface for travel rules and certificates; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_branches import add_branch_option
from vetora.cli_dispatch import (
    Spec,
    add_animal_argument,
    add_as_of_argument,
    add_date_argument,
    add_group,
    add_id_argument,
    add_instant_argument,
    add_limit_argument,
    add_owner_argument,
    add_status_argument,
    spec_table,
    table_handler,
)
from vetora.travel import (
    EFFECTIVE_STATUSES,
    create_certificate,
    get_certificate,
    list_certificates,
    record_clinical_exam,
    record_tapeworm_treatment,
    update_certificate,
)
from vetora.travel_lifecycle import (
    cancel_certificate,
    certificate_readiness,
    issue_certificate,
    use_certificate,
)
from vetora.travel_reporting import (
    branch_travel_summary,
    destination_travel_summary,
    expiring_certificates,
)
from vetora.travel_rules import get_travel_rule, list_travel_rules, set_travel_rule


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    rule = add_group(commands, "travel-rule", "destination entry requirements")
    rule_set = rule.add_parser("set", help="record or replace one destination rule")
    rule_set.add_argument("--country", required=True, help="destination country, e.g. GB")
    rule_set.add_argument("--rabies", action=argparse.BooleanOptionalAction, default=True)
    rule_set.add_argument("--rabies-min-days", type=int, default=21)
    rule_set.add_argument("--tapeworm", action=argparse.BooleanOptionalAction, default=False)
    rule_set.add_argument("--tapeworm-window-hours", type=int)
    rule_set.add_argument("--exam-window-hours", type=int, default=240)
    rule_set.add_argument("--notes")
    rule.add_parser("list", help="list destination rules")
    rule_show = rule.add_parser("show", help="show one destination rule")
    rule_show.add_argument("--country", required=True)

    certificate = add_group(commands, "travel-certificate", "travel health certificates")
    add = certificate.add_parser("add", help="open a draft certificate")
    add_animal_argument(add, required=True)
    add.add_argument("--destination", required=True, help="destination country, e.g. GB")
    add_date_argument(add, "--travel-on", required=True)
    add.add_argument("--vaccination-id", type=int, help="rabies dose relied on")
    add.add_argument("--notes")
    add_branch_option(add)
    listing = certificate.add_parser("list", help="list certificates by travel date")
    add_animal_argument(listing)
    add_owner_argument(listing)
    add_status_argument(listing, EFFECTIVE_STATUSES)
    listing.add_argument("--destination", help="only this destination country")
    add_branch_option(listing, only=True)
    add_limit_argument(listing)
    for verb, help_text in (
        ("show", "show one certificate"),
        ("readiness", "list unmet destination requirements for a draft"),
    ):
        step = certificate.add_parser(verb, help=help_text)
        add_id_argument(step, "certificate_id")
        if verb == "readiness":
            add_as_of_argument(step)
    update = certificate.add_parser("update", help="revise a draft and refresh snapshots")
    add_id_argument(update, "certificate_id")
    update.add_argument("--destination")
    add_date_argument(update, "--travel-on")
    update.add_argument("--vaccination-id", type=int)
    update.add_argument("--notes")
    exam = certificate.add_parser("record-exam", help="stamp the clinical examination")
    add_id_argument(exam, "certificate_id")
    exam.add_argument("--veterinarian-id", type=int, required=True)
    add_instant_argument(exam, "--at")
    tapeworm = certificate.add_parser("record-tapeworm", help="stamp tapeworm treatment")
    add_id_argument(tapeworm, "certificate_id")
    tapeworm.add_argument("--staff-id", type=int, required=True)
    add_instant_argument(tapeworm, "--at")
    issue = certificate.add_parser("issue", help="issue a ready draft (veterinarian)")
    add_id_argument(issue, "certificate_id")
    issue.add_argument("--veterinarian-id", type=int, required=True)
    issue.add_argument("--certificate-number", required=True)
    add_instant_argument(issue, "--at")
    use = certificate.add_parser("use", help="mark an issued certificate used")
    add_id_argument(use, "certificate_id")
    add_instant_argument(use, "--at")
    cancel = certificate.add_parser("cancel", help="cancel a draft or issued certificate")
    add_id_argument(cancel, "certificate_id")
    cancel.add_argument("--reason", required=True)
    add_instant_argument(cancel, "--at")
    expiring = certificate.add_parser("expiring", help="issued certificates travelling soon")
    add_as_of_argument(expiring)
    expiring.add_argument("--within-days", type=int, default=30)
    add_branch_option(expiring, only=True)
    add_limit_argument(expiring)
    branch_summary = certificate.add_parser(
        "branch-summary", help="certificates per branch, zeroes included"
    )
    add_as_of_argument(branch_summary)
    destination_summary = certificate.add_parser(
        "destination-summary", help="certificates per destination, zeroes included"
    )
    add_as_of_argument(destination_summary)
    add_branch_option(destination_summary, only=True)


_SPECS: dict[tuple[str, str], Spec] = spec_table(
    "travel-rule",
    (
        (
            "set",
            set_travel_rule,
            (
                "country rabies rabies_min_days tapeworm tapeworm_window_hours",
                "exam_window_hours notes",
            ),
            True,
        ),
        ("list", list_travel_rules, "", False),
        ("show", get_travel_rule, "country", False),
    ),
) | spec_table(
    "travel-certificate",
    (
        (
            "add",
            create_certificate,
            "animal_id destination travel_on vaccination_id notes branch",
            True,
        ),
        (
            "list",
            list_certificates,
            "animal_id owner_id status destination branch limit",
            False,
        ),
        ("show", get_certificate, "certificate_id", False),
        (
            "update",
            update_certificate,
            "certificate_id destination travel_on vaccination_id notes",
            True,
        ),
        ("record-exam", record_clinical_exam, "certificate_id veterinarian_id at", True),
        ("record-tapeworm", record_tapeworm_treatment, "certificate_id staff_id at", True),
        ("readiness", certificate_readiness, "certificate_id as_of", False),
        (
            "issue",
            issue_certificate,
            "certificate_id veterinarian_id certificate_number at",
            True,
        ),
        ("use", use_certificate, "certificate_id at", True),
        ("cancel", cancel_certificate, "certificate_id reason at", True),
        ("expiring", expiring_certificates, "as_of within_days branch limit", False),
        ("branch-summary", branch_travel_summary, "as_of", False),
        ("destination-summary", destination_travel_summary, "as_of branch", False),
    ),
)

_RENAMES = {
    ("travel-rule", "set"): {"rabies": "rabies_required", "tapeworm": "tapeworm_required"},
    ("travel-certificate", "add"): {"destination": "destination_country"},
    ("travel-certificate", "list"): {"destination": "destination_country"},
    ("travel-certificate", "update"): {"destination": "destination_country"},
}

handle = table_handler(_SPECS, _RENAMES)
