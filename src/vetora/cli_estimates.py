"""CLI surface for treatment estimates and client consent; parsing only."""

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
from vetora.estimates import CONSENT_CHANNELS, EFFECTIVE_STATUSES, create_estimate, list_estimates
from vetora.estimates_consent import record_estimate_consent
from vetora.estimates_conversion import convert_estimate, record_estimate_deposit
from vetora.estimates_document import estimate_document
from vetora.estimates_lifecycle import (
    accept_estimate,
    decline_estimate,
    revise_estimate,
    send_estimate,
)
from vetora.estimates_lines import (
    add_estimate_line,
    estimate_detail,
    remove_estimate_line,
    update_estimate,
)
from vetora.estimates_reporting import (
    branch_acceptance,
    creator_acceptance,
    estimate_pipeline,
    estimate_variance,
    expiring_soon,
)
from vetora.payments import PAYMENT_METHODS


def _add_terms(parser: argparse.ArgumentParser, *, creating: bool = False) -> None:
    # Creating defaults the terms; updating leaves them untouched
    # unless named, so only the create parser carries defaults.
    parser.add_argument(
        "--discount", default="0" if creating else None, help="discount amount, e.g. 10.00"
    )
    parser.add_argument(
        "--tax-rate-bps", type=int, default=0 if creating else None, help="tax rate in basis points"
    )
    parser.add_argument("--deposit", help="fixed deposit amount, e.g. 100.00")
    parser.add_argument(
        "--deposit-percent-bps", type=int, help="deposit as basis points of the total (2500 = 25%)"
    )


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    estimate = add_group(commands, "estimate", "treatment estimates and client consent")
    create = estimate.add_parser("create", help="draft an estimate for an animal")
    add_animal_argument(create, required=True)
    create.add_argument("--title", required=True)
    add_date_argument(create, "--valid-until", required=True)
    create.add_argument("--branch", help="branch code (default: main branch)")
    _add_terms(create, creating=True)
    create.add_argument("--notes")

    listing = estimate.add_parser("list", help="list estimates, newest first")
    add_animal_argument(listing)
    listing.add_argument("--owner-id", type=int)
    listing.add_argument("--branch", help="branch code")
    add_status_argument(listing, EFFECTIVE_STATUSES)
    listing.add_argument("--created-by")
    add_limit_argument(listing)

    verbs = add_id_verbs(
        estimate,
        (
            "show",
            "document",
            "add-line",
            "remove-line",
            "update",
            "send",
            "consent",
            "accept",
            "decline",
            "revise",
            "convert",
            "deposit",
        ),
        id_dest="estimate_id",
        noun="estimate",
    )
    add_line = verbs["add-line"]
    add_line.add_argument("--description")
    add_line.add_argument("--price-code")
    add_line.add_argument("--medicine-sku")
    add_line.add_argument("--quantity", type=int, default=1)
    add_line.add_argument("--unit-price", help="unit price, e.g. 25.00")
    verbs["remove-line"].add_argument("--line-id", type=int, required=True)
    update = verbs["update"]
    update.add_argument("--title")
    add_date_argument(update, "--valid-until")
    _add_terms(update)
    update.add_argument(
        "--clear-deposit", action="store_true", help="remove any deposit requirement"
    )
    update.add_argument("--notes")
    add_instant_argument(verbs["send"], "--sent-at")
    consent = verbs["consent"]
    consent.add_argument("--accepted-by", required=True, help="client who consented")
    consent.add_argument("--channel", choices=CONSENT_CHANNELS, required=True)
    add_instant_argument(consent, "--recorded-at")
    consent.add_argument("--consent-text", help="exact text shown (default: standard wording)")
    consent.add_argument("--consent-text-version")
    consent.add_argument("--notes")
    add_instant_argument(verbs["accept"], "--decided-at")
    verbs["decline"].add_argument("--reason", required=True)
    add_instant_argument(verbs["decline"], "--decided-at")
    revise = verbs["revise"]
    revise.add_argument("--title")
    add_date_argument(revise, "--valid-until")
    revise.add_argument("--notes")
    add_instant_argument(verbs["convert"], "--converted-at")
    deposit = verbs["deposit"]
    deposit.add_argument("--amount", required=True, help="deposit amount, e.g. 50.00")
    deposit.add_argument("--method", choices=PAYMENT_METHODS, required=True)
    deposit.add_argument("--reference")
    add_instant_argument(deposit, "--paid-at")

    expiring = estimate.add_parser("expiring", help="sent estimates expiring soon")
    add_as_of_argument(expiring)
    expiring.add_argument("--within-days", type=int, default=7)
    expiring.add_argument("--branch", help="branch code")
    add_limit_argument(expiring)

    variance = estimate.add_parser("variance", help="estimate versus invoiced actuals")
    variance.add_argument("--branch", help="branch code")
    add_limit_argument(variance)

    pipeline = estimate.add_parser("pipeline", help="counts and money by effective status")
    pipeline.add_argument("--branch", help="branch code")

    for name, help_text in (
        ("branch-summary", "acceptance rate per branch"),
        ("creator-summary", "acceptance rate per creator"),
    ):
        add_period_arguments(estimate.add_parser(name, help=help_text))


_SPECS: dict[tuple[str, str], Spec] = {
    ("estimate", "create"): (
        create_estimate,
        (
            "animal_id",
            "title",
            "valid_until",
            "branch",
            "discount",
            "tax_rate_bps",
            "deposit",
            "deposit_percent_bps",
            "notes",
        ),
        True,
    ),
    ("estimate", "list"): (
        list_estimates,
        ("animal_id", "owner_id", "branch", "status", "created_by", "limit"),
        False,
    ),
    ("estimate", "show"): (estimate_detail, ("estimate_id",), False),
    ("estimate", "document"): (estimate_document, ("estimate_id",), False),
    ("estimate", "add-line"): (
        add_estimate_line,
        ("estimate_id", "description", "price_code", "medicine_sku", "quantity", "unit_price"),
        True,
    ),
    ("estimate", "remove-line"): (remove_estimate_line, ("estimate_id", "line_id"), True),
    ("estimate", "update"): (
        update_estimate,
        (
            "estimate_id",
            "title",
            "valid_until",
            "discount",
            "tax_rate_bps",
            "deposit",
            "deposit_percent_bps",
            "clear_deposit",
            "notes",
        ),
        True,
    ),
    ("estimate", "send"): (send_estimate, ("estimate_id", "sent_at"), True),
    ("estimate", "consent"): (
        record_estimate_consent,
        (
            "estimate_id",
            "accepted_by",
            "channel",
            "recorded_at",
            "consent_text",
            "consent_text_version",
            "notes",
        ),
        True,
    ),
    ("estimate", "accept"): (accept_estimate, ("estimate_id", "decided_at"), True),
    ("estimate", "decline"): (decline_estimate, ("estimate_id", "reason", "decided_at"), True),
    ("estimate", "revise"): (
        revise_estimate,
        ("estimate_id", "title", "valid_until", "notes"),
        True,
    ),
    ("estimate", "convert"): (convert_estimate, ("estimate_id", "converted_at"), True),
    ("estimate", "deposit"): (
        record_estimate_deposit,
        ("estimate_id", "amount", "method", "reference", "paid_at"),
        True,
    ),
    ("estimate", "expiring"): (expiring_soon, ("as_of", "within_days", "branch", "limit"), False),
    ("estimate", "variance"): (estimate_variance, ("branch", "limit"), False),
    ("estimate", "pipeline"): (estimate_pipeline, ("branch",), False),
    ("estimate", "branch-summary"): (branch_acceptance, ("from_date", "to_date"), False),
    ("estimate", "creator-summary"): (creator_acceptance, ("from_date", "to_date"), False),
}

handle = table_handler(_SPECS)
