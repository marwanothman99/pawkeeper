"""CLI surface for diagnostic imaging; parsing and formatting only."""

from __future__ import annotations

import argparse
from typing import Any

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
)
from vetora.imaging import (
    BODY_REGIONS,
    MODALITIES,
    PRIORITIES,
    SEDATION_TYPES,
    STATUSES,
    cancel_study,
    list_studies,
    perform_study,
    request_study,
    schedule_study,
)
from vetora.imaging_reporting import (
    branch_summary,
    critical_uncommunicated,
    modality_summary,
    turnaround,
    unreported_overdue,
)
from vetora.imaging_reports import (
    add_measurement,
    close_study,
    communicate_critical,
    report_study,
    study_detail,
)


def _add_overdue_arguments(parser: argparse.ArgumentParser) -> None:
    add_as_of_argument(parser)
    parser.add_argument("--days", type=int, default=2, help="window in days (default 2)")
    add_limit_argument(parser)


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    imaging = add_group(commands, "imaging", "diagnostic imaging studies and reports")
    request = imaging.add_parser("request", help="request an imaging study")
    add_animal_argument(request, required=True)
    request.add_argument("--modality", choices=MODALITIES, required=True)
    request.add_argument("--body-region", choices=BODY_REGIONS, required=True)
    request.add_argument("--indication", required=True, help="clinical indication")
    request.add_argument("--requested-by", type=int, required=True, help="staff id")
    request.add_argument("--branch", help="branch code (default: requester's home branch)")
    request.add_argument("--visit-id", type=int)
    request.add_argument("--priority", choices=PRIORITIES, default="routine")
    add_instant_argument(request, "--requested-at")
    request.add_argument("--sedation-type", choices=SEDATION_TYPES, default="none")
    request.add_argument("--sedation-notes", help="anaesthesia link note (required if sedated)")
    request.add_argument("--external-referral", action="store_true", help="referred out")
    request.add_argument("--external-provider", help="external imaging provider")
    request.add_argument("--fee", help="quoted fee, e.g. 120.00")
    request.add_argument("--notes")
    listing = imaging.add_parser("list", help="list imaging studies, urgent first")
    add_animal_argument(listing)
    listing.add_argument("--branch", help="branch code")
    listing.add_argument("--modality", choices=MODALITIES)
    add_status_argument(listing, STATUSES)
    listing.add_argument("--priority", choices=PRIORITIES)
    add_limit_argument(listing)
    show = imaging.add_parser("show", help="show a study with its report and measurements")
    show.add_argument("study_id", type=int)
    schedule = imaging.add_parser("schedule", help="schedule (or reschedule) a study")
    schedule.add_argument("study_id", type=int)
    add_instant_argument(schedule, "--scheduled-at", required=True)
    perform = imaging.add_parser("perform", help="mark a study performed")
    perform.add_argument("study_id", type=int)
    perform.add_argument("--performed-by", type=int, required=True, help="staff id")
    add_instant_argument(perform, "--performed-at")
    cancel = imaging.add_parser("cancel", help="cancel a study before it is performed")
    cancel.add_argument("study_id", type=int)
    cancel.add_argument("--reason", required=True)
    add_instant_argument(cancel, "--cancelled-at")
    report = imaging.add_parser("report", help="report a performed study")
    report.add_argument("study_id", type=int)
    report.add_argument("--reporter-id", type=int, required=True, help="veterinarian id")
    report.add_argument("--findings", required=True)
    report.add_argument("--impression", required=True)
    report.add_argument("--recommendation")
    report.add_argument("--critical", action="store_true", help="critical findings")
    add_instant_argument(report, "--reported-at")
    measure = imaging.add_parser("measure", help="record a measurement on a performed study")
    measure.add_argument("study_id", type=int)
    measure.add_argument("--label", required=True)
    measure.add_argument("--value", type=float, required=True)
    measure.add_argument("--unit", required=True)
    measure.add_argument("--recorded-by", type=int, required=True, help="staff id")
    add_instant_argument(measure, "--recorded-at")
    communicate = imaging.add_parser("communicate", help="record critical findings communicated")
    communicate.add_argument("study_id", type=int)
    communicate.add_argument("--communicated-to", required=True, help="who was told")
    add_instant_argument(communicate, "--communicated-at")
    close = imaging.add_parser("close", help="close a reported study")
    close.add_argument("study_id", type=int)
    overdue = imaging.add_parser(
        "unreported-overdue", help="performed studies awaiting a report past the window"
    )
    _add_overdue_arguments(overdue)
    critical = imaging.add_parser(
        "critical-uncommunicated", help="critical reports not yet communicated"
    )
    add_as_of_argument(critical)
    add_limit_argument(critical)
    turn = imaging.add_parser("turnaround", help="turnaround minutes per modality")
    turn.add_argument("--branch", help="branch code")
    add_period_arguments(turn)
    modalities = imaging.add_parser(
        "modality-summary", help="studies per modality, zeroes included"
    )
    add_period_arguments(modalities)
    branches = imaging.add_parser("branch-summary", help="studies per branch, zeroes included")
    add_period_arguments(branches)


_SPECS: dict[tuple[str, str], Spec] = {
    ("imaging", "request"): (
        request_study,
        (
            "animal_id",
            "modality",
            "body_region",
            "indication",
            "requested_by",
            "branch",
            "visit_id",
            "priority",
            "requested_at",
            "sedation_type",
            "sedation_notes",
            "external_referral",
            "external_provider",
            "fee",
            "notes",
        ),
        True,
    ),
    ("imaging", "list"): (
        list_studies,
        ("animal_id", "branch", "modality", "status", "priority", "limit"),
        False,
    ),
    ("imaging", "show"): (study_detail, ("study_id",), False),
    ("imaging", "schedule"): (schedule_study, ("study_id", "scheduled_at"), True),
    ("imaging", "perform"): (
        perform_study,
        ("study_id", "performed_by", "performed_at"),
        True,
    ),
    ("imaging", "cancel"): (cancel_study, ("study_id", "reason", "cancelled_at"), True),
    ("imaging", "report"): (
        report_study,
        (
            "study_id",
            "reporter_id",
            "findings",
            "impression",
            "recommendation",
            "critical",
            "reported_at",
        ),
        True,
    ),
    ("imaging", "measure"): (
        add_measurement,
        ("study_id", "label", "value", "unit", "recorded_by", "recorded_at"),
        True,
    ),
    ("imaging", "communicate"): (
        communicate_critical,
        ("study_id", "communicated_to", "communicated_at"),
        True,
    ),
    ("imaging", "close"): (close_study, ("study_id",), True),
    ("imaging", "unreported-overdue"): (
        unreported_overdue,
        ("as_of", "days", "limit"),
        False,
    ),
    ("imaging", "critical-uncommunicated"): (
        critical_uncommunicated,
        ("as_of", "limit"),
        False,
    ),
    ("imaging", "turnaround"): (turnaround, ("branch", "from_date", "to_date"), False),
    ("imaging", "modality-summary"): (modality_summary, ("from_date", "to_date"), False),
    ("imaging", "branch-summary"): (branch_summary, ("from_date", "to_date"), False),
}

handle = table_handler(_SPECS)
