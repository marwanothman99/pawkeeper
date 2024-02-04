"""CLI surface for reporting; parsing and formatting only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.audit import list_audit_log
from vetora.cli_dispatch import Spec, dispatch_spec
from vetora.reminders import REMINDER_STATUSES, generate_reminders, list_reminders, mark_reminder
from vetora.reporting import (
    clinical_report,
    operations_summary,
    outstanding_balances,
    revenue_report,
    utilisation_report,
    vaccination_report,
)
from vetora.store import Store
from vetora.surgery_reporting import surgery_report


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
        command.add_argument("--from", dest="from_date", required=True, help="YYYY-MM-DD")
        command.add_argument("--to", dest="to_date", required=True, help="YYYY-MM-DD")
    surgery = report.add_parser(
        "surgery", help="theatre utilisation and case outcomes over a period"
    )
    surgery.add_argument("--from", dest="from_date", required=True, help="YYYY-MM-DD")
    surgery.add_argument("--to", dest="to_date", required=True, help="YYYY-MM-DD")
    surgery.add_argument("--branch", help="branch code")
    balances = report.add_parser("balances", help="owners with outstanding balances")
    balances.add_argument("--limit", type=int, default=100)
    vaccinations = report.add_parser("vaccinations", help="overdue and due-soon boosters")
    vaccinations.add_argument("--on", dest="on_date", required=True, help="YYYY-MM-DD")
    vaccinations.add_argument("--within-days", type=int, default=30)
    summary = report.add_parser("summary", help="one-day operations summary")
    summary.add_argument("--date", required=True, help="YYYY-MM-DD")

    audit = commands.add_parser("audit", help="audit log").add_subparsers(
        dest="action", required=True
    )
    listing = audit.add_parser("list", help="list audit entries, newest first")
    listing.add_argument("--by-actor", dest="actor_filter")
    listing.add_argument("--entity")
    listing.add_argument("--entity-id", type=int)
    listing.add_argument("--audit-action", dest="audit_action")
    listing.add_argument("--since", help="ISO-8601 with timezone")
    listing.add_argument("--until", help="ISO-8601 with timezone")
    listing.add_argument("--limit", type=int, default=200)

    reminder = commands.add_parser("reminder", help="reminder outbox").add_subparsers(
        dest="action", required=True
    )
    generate = reminder.add_parser("generate", help="collect reminders for due work")
    generate.add_argument("--on", dest="on_date", required=True, help="YYYY-MM-DD")
    generate.add_argument("--within-days", type=int, default=7)
    listing = reminder.add_parser("list", help="list reminders")
    listing.add_argument("--status", choices=REMINDER_STATUSES, default="pending")
    listing.add_argument("--limit", type=int, default=200)
    for verb in ("mark-sent", "mark-failed", "cancel"):
        step = reminder.add_parser(verb, help=f"mark a reminder {verb}")
        step.add_argument("reminder_id", type=int)
        step.set_defaults(outcome=verb.replace("mark-", ""), error=None)
        if verb == "mark-failed":
            step.add_argument("--error", required=True)


# Dispatch table, as in cli_registry: (command, action) -> domain
# function, the argparse dests it takes, and whether it is a mutation
# needing the audited actor. Dests that differ from the domain
# parameter name are renamed through _RENAMES.
_SPECS: dict[tuple[str, str], Spec] = {
    ("report", "revenue"): (revenue_report, ("from_date", "to_date"), False),
    ("report", "utilisation"): (utilisation_report, ("from_date", "to_date"), False),
    ("report", "clinical"): (clinical_report, ("from_date", "to_date"), False),
    ("report", "surgery"): (surgery_report, ("from_date", "to_date", "branch"), False),
    ("report", "balances"): (outstanding_balances, ("limit",), False),
    ("report", "vaccinations"): (vaccination_report, ("on_date", "within_days"), False),
    ("report", "summary"): (operations_summary, ("date",), False),
    ("audit", "list"): (
        list_audit_log,
        ("actor_filter", "entity", "entity_id", "audit_action", "since", "until", "limit"),
        False,
    ),
    ("reminder", "generate"): (generate_reminders, ("on_date", "within_days"), True),
    ("reminder", "list"): (list_reminders, ("status", "limit"), False),
    ("reminder", "mark-sent"): (mark_reminder, ("reminder_id", "outcome", "error"), True),
    ("reminder", "mark-failed"): (mark_reminder, ("reminder_id", "outcome", "error"), True),
    ("reminder", "cancel"): (mark_reminder, ("reminder_id", "outcome", "error"), True),
}
_RENAMES = {
    ("report", "summary"): {"date": "on_date"},
    ("audit", "list"): {"actor_filter": "actor", "audit_action": "action"},
}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    spec = _SPECS.get((args.command, args.action))
    if spec is None:
        return None
    return dispatch_spec(store, args, spec, _RENAMES.get((args.command, args.action)))
