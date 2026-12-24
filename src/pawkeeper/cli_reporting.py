"""CLI surface for reporting; parsing and formatting only."""

from __future__ import annotations

import argparse
from typing import Any

from pawkeeper.audit import list_audit_log
from pawkeeper.cli_dispatch import (
    Spec,
    add_branch_argument,
    add_date_argument,
    add_id_verbs,
    add_instant_argument,
    add_limit_argument,
    add_period_arguments,
    add_status_argument,
    spec_table,
    table_handler,
)
from pawkeeper.reminders import REMINDER_STATUSES, generate_reminders, list_reminders, mark_reminder
from pawkeeper.reporting import (
    clinical_report,
    operations_summary,
    outstanding_balances,
    revenue_report,
    utilisation_report,
    vaccination_report,
)
from pawkeeper.surgery_reporting import surgery_report


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    report = commands.add_parser("report", help="operational reports").add_subparsers(
        dest="action", required=True
    )
    for name, help_text in (
        ("revenue", "payments by method and day over a period"),
        ("utilisation", "booked minutes and animal-nights over a period"),
        ("clinical", "visits, diagnoses and treatments over a period"),
    ):
        command = report.add_parser(name, help=help_text)
        add_period_arguments(command, required=True)
    surgery = report.add_parser(
        "surgery", help="theatre utilisation and case outcomes over a period"
    )
    add_period_arguments(surgery, required=True)
    add_branch_argument(surgery)
    balances = report.add_parser("balances", help="owners with outstanding balances")
    add_limit_argument(balances, default=100)
    vaccinations = report.add_parser("vaccinations", help="overdue and due-soon boosters")
    add_date_argument(vaccinations, "--on", required=True, dest="on_date")
    vaccinations.add_argument("--within-days", type=int, default=30)
    summary = report.add_parser("summary", help="one-day operations summary")
    add_date_argument(summary, "--date", required=True)

    audit = commands.add_parser("audit", help="audit log").add_subparsers(
        dest="action", required=True
    )
    listing = audit.add_parser("list", help="list audit entries, newest first")
    listing.add_argument("--by-actor", dest="actor_filter")
    listing.add_argument("--entity")
    listing.add_argument("--entity-id", type=int)
    listing.add_argument("--audit-action", dest="audit_action")
    add_instant_argument(listing, "--since")
    add_instant_argument(listing, "--until")
    add_limit_argument(listing)

    reminder = commands.add_parser("reminder", help="reminder outbox").add_subparsers(
        dest="action", required=True
    )
    generate = reminder.add_parser("generate", help="collect reminders for due work")
    add_date_argument(generate, "--on", required=True, dest="on_date")
    generate.add_argument("--within-days", type=int, default=7)
    listing = reminder.add_parser("list", help="list reminders")
    add_status_argument(listing, REMINDER_STATUSES, default="pending")
    add_limit_argument(listing)
    steps = add_id_verbs(
        reminder,
        ("mark-sent", "mark-failed", "cancel"),
        id_dest="reminder_id",
        noun="a reminder",
        help_template="mark {noun} {verb}",
    )
    for verb, step in steps.items():
        step.set_defaults(outcome=verb.replace("mark-", ""), error=None)
    steps["mark-failed"].add_argument("--error", required=True)


# Dispatch table, as in cli_registry: (command, action) -> domain
# function, the argparse dests it takes, and whether it is a mutation
# needing the audited actor. Dests that differ from the domain
# parameter name are renamed through _RENAMES.
_SPECS: dict[tuple[str, str], Spec] = (
    spec_table(
        "report",
        (
            ("revenue", revenue_report, "from_date to_date", False),
            ("utilisation", utilisation_report, "from_date to_date", False),
            ("clinical", clinical_report, "from_date to_date", False),
            ("surgery", surgery_report, "from_date to_date branch", False),
            ("balances", outstanding_balances, "limit", False),
            ("vaccinations", vaccination_report, "on_date within_days", False),
            ("summary", operations_summary, "date", False),
        ),
    )
    | spec_table(
        "audit",
        (
            (
                "list",
                list_audit_log,
                "actor_filter entity entity_id audit_action since until limit",
                False,
            ),
        ),
    )
    | spec_table(
        "reminder",
        (
            ("generate", generate_reminders, "on_date within_days", True),
            ("list", list_reminders, "status limit", False),
            ("mark-sent", mark_reminder, "reminder_id outcome error", True),
            ("mark-failed", mark_reminder, "reminder_id outcome error", True),
            ("cancel", mark_reminder, "reminder_id outcome error", True),
        ),
    )
)
_RENAMES = {
    ("report", "summary"): {"date": "on_date"},
    ("audit", "list"): {"actor_filter": "actor", "audit_action": "action"},
}


handle = table_handler(_SPECS, _RENAMES)
