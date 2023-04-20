"""CLI surface for reporting; parsing and formatting only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.reporting import (
    clinical_report,
    operations_summary,
    outstanding_balances,
    revenue_report,
    utilisation_report,
    vaccination_report,
)
from vetora.store import Store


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
    balances = report.add_parser("balances", help="owners with outstanding balances")
    balances.add_argument("--limit", type=int, default=100)
    vaccinations = report.add_parser("vaccinations", help="overdue and due-soon boosters")
    vaccinations.add_argument("--on", dest="on_date", required=True, help="YYYY-MM-DD")
    vaccinations.add_argument("--within-days", type=int, default=30)
    summary = report.add_parser("summary", help="one-day operations summary")
    summary.add_argument("--date", required=True, help="YYYY-MM-DD")


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    if args.command != "report":
        return None
    if args.action == "revenue":
        return revenue_report(store, from_date=args.from_date, to_date=args.to_date)
    if args.action == "utilisation":
        return utilisation_report(store, from_date=args.from_date, to_date=args.to_date)
    if args.action == "clinical":
        return clinical_report(store, from_date=args.from_date, to_date=args.to_date)
    if args.action == "balances":
        return outstanding_balances(store, limit=args.limit)
    if args.action == "vaccinations":
        return vaccination_report(store, on_date=args.on_date, within_days=args.within_days)
    return operations_summary(store, on_date=args.date)
