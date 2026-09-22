"""CLI surface for complaints and feedback; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_branches import add_branch_option
from vetora.cli_dispatch import (
    Spec,
    add_animal_argument,
    add_as_of_argument,
    add_group,
    add_id_argument,
    add_instant_argument,
    add_limit_argument,
    add_owner_argument,
    add_period_arguments,
    add_status_argument,
    table_handler,
)
from vetora.complaint_lifecycle import (
    acknowledge_complaint,
    assign_complaint,
    close_complaint,
    escalate_complaint,
    investigate_complaint,
    respond_complaint,
)
from vetora.complaint_reporting import (
    acknowledgement_overdue,
    branch_complaint_summary,
    category_complaint_summary,
    complaint_assignee_workload,
    complaint_sla_summary,
    escalated_ageing,
    repeat_complaint_clients,
    response_overdue,
    severity_complaint_summary,
)
from vetora.complaints import (
    CATEGORIES,
    CHANNELS,
    SEVERITIES,
    STATUSES,
    create_complaint,
    get_complaint,
    list_complaints,
)
from vetora.feedback import (
    SOURCES,
    branch_feedback_distribution,
    branch_feedback_summary,
    detractor_feedback,
    get_feedback,
    list_feedback,
    record_feedback,
    source_feedback_summary,
)


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    complaint = add_group(commands, "complaint", "client complaints and their SLAs")
    add = complaint.add_parser("add", help="log a client complaint")
    add_owner_argument(add, required=True)
    add_animal_argument(add)
    add.add_argument("--category", choices=CATEGORIES, required=True)
    add.add_argument("--description", required=True)
    add.add_argument("--channel", choices=CHANNELS, default="phone")
    add.add_argument("--severity", choices=SEVERITIES, default="medium")
    add_instant_argument(add, "--received-at")
    add.add_argument("--assigned-to", type=int, help="staff id who owns it")
    add_branch_option(add)
    listing = complaint.add_parser("list", help="list complaints, oldest first")
    add_owner_argument(listing)
    add_animal_argument(listing)
    add_status_argument(listing, STATUSES)
    listing.add_argument("--category", choices=CATEGORIES)
    listing.add_argument("--severity", choices=SEVERITIES)
    listing.add_argument("--assigned-to", type=int)
    add_branch_option(listing, only=True)
    add_limit_argument(listing)
    show = complaint.add_parser("show", help="show one complaint")
    add_id_argument(show, "complaint_id")
    assign = complaint.add_parser("assign", help="hand a complaint to a staff member")
    add_id_argument(assign, "complaint_id")
    assign.add_argument("--staff-id", type=int, required=True)
    for verb, help_text in (
        ("acknowledge", "stamp the acknowledgement to the client"),
        ("investigate", "start investigating"),
    ):
        step = complaint.add_parser(verb, help=help_text)
        add_id_argument(step, "complaint_id")
        add_instant_argument(step, "--at")
    escalate = complaint.add_parser("escalate", help="escalate an open complaint")
    add_id_argument(escalate, "complaint_id")
    escalate.add_argument("--reason")
    add_instant_argument(escalate, "--at")
    respond = complaint.add_parser("respond", help="send the substantive response")
    add_id_argument(respond, "complaint_id")
    respond.add_argument("--resolution", required=True)
    add_instant_argument(respond, "--at")
    close = complaint.add_parser("close", help="close a responded complaint")
    add_id_argument(close, "complaint_id")
    close.add_argument("--goodwill", help="goodwill gesture, e.g. 25.00")
    for verb, help_text in (
        ("ack-overdue", "unacknowledged past the two-day SLA"),
        ("response-overdue", "unanswered past the fourteen-day SLA"),
        ("escalated", "escalated complaints, longest first"),
    ):
        ageing = complaint.add_parser(verb, help=help_text)
        add_as_of_argument(ageing)
        add_branch_option(ageing, only=True)
        add_limit_argument(ageing)
    repeat = complaint.add_parser("repeat-clients", help="clients who keep complaining")
    repeat.add_argument("--min-count", type=int, default=3)
    add_period_arguments(repeat)
    add_branch_option(repeat, only=True)
    add_limit_argument(repeat)
    branch_summary = complaint.add_parser(
        "branch-summary", help="complaints and SLA breaches per branch"
    )
    add_as_of_argument(branch_summary)
    add_period_arguments(branch_summary)
    category_summary = complaint.add_parser(
        "category-summary", help="complaints per category, zeroes included"
    )
    add_period_arguments(category_summary)
    add_branch_option(category_summary, only=True)
    severity_summary = complaint.add_parser(
        "severity-summary", help="complaints per severity, zeroes included"
    )
    add_period_arguments(severity_summary)
    add_branch_option(severity_summary, only=True)
    sla_summary = complaint.add_parser(
        "sla-summary", help="acknowledgement and response SLA per branch"
    )
    add_period_arguments(sla_summary)
    workload = complaint.add_parser("assignee-workload", help="open complaint load per assignee")
    add_as_of_argument(workload)
    add_branch_option(workload, only=True)
    add_limit_argument(workload)

    feedback = add_group(commands, "feedback", "client feedback surveys")
    record = feedback.add_parser("record", help="record a feedback survey")
    add_owner_argument(record, required=True)
    add_animal_argument(record)
    record.add_argument("--rating", type=int, required=True, help="1-5")
    record.add_argument("--nps", type=int, help="0-10 promoter score")
    record.add_argument("--comment")
    record.add_argument("--visit-reference", help="e.g. visit:12")
    record.add_argument("--source", choices=SOURCES, default="in_clinic")
    add_instant_argument(record, "--submitted-at")
    add_branch_option(record)
    surveys = feedback.add_parser("list", help="list surveys, newest first")
    add_owner_argument(surveys)
    add_animal_argument(surveys)
    surveys.add_argument("--source", choices=SOURCES)
    surveys.add_argument("--min-rating", type=int)
    add_period_arguments(surveys)
    add_branch_option(surveys, only=True)
    add_limit_argument(surveys)
    show_survey = feedback.add_parser("show", help="show one survey")
    show_survey.add_argument("survey_id", type=int)
    branch_ratings = feedback.add_parser("branch-summary", help="rating average and NPS per branch")
    add_period_arguments(branch_ratings)
    source_ratings = feedback.add_parser("source-summary", help="rating average and NPS per source")
    add_period_arguments(source_ratings)
    add_branch_option(source_ratings, only=True)
    detractors = feedback.add_parser(
        "detractors", help="unhappy clients to follow up, newest first"
    )
    add_period_arguments(detractors)
    add_branch_option(detractors, only=True)
    add_limit_argument(detractors)
    distribution = feedback.add_parser(
        "distribution", help="rating spread and NPS bands per branch"
    )
    add_period_arguments(distribution)


_AGEING_FIELDS = ("as_of", "branch", "limit")

_SPECS: dict[tuple[str, str], Spec] = {
    ("complaint", "add"): (
        create_complaint,
        (
            "owner_id",
            "animal_id",
            "category",
            "description",
            "channel",
            "severity",
            "received_at",
            "assigned_to",
            "branch",
        ),
        True,
    ),
    ("complaint", "list"): (
        list_complaints,
        (
            "owner_id",
            "animal_id",
            "status",
            "category",
            "severity",
            "assigned_to",
            "branch",
            "limit",
        ),
        False,
    ),
    ("complaint", "show"): (get_complaint, ("complaint_id",), False),
    ("complaint", "assign"): (assign_complaint, ("complaint_id", "staff_id"), True),
    ("complaint", "acknowledge"): (
        acknowledge_complaint,
        ("complaint_id", "at"),
        True,
    ),
    ("complaint", "investigate"): (
        investigate_complaint,
        ("complaint_id", "at"),
        True,
    ),
    ("complaint", "escalate"): (
        escalate_complaint,
        ("complaint_id", "reason", "at"),
        True,
    ),
    ("complaint", "respond"): (
        respond_complaint,
        ("complaint_id", "resolution", "at"),
        True,
    ),
    ("complaint", "close"): (close_complaint, ("complaint_id", "goodwill"), True),
    ("complaint", "ack-overdue"): (acknowledgement_overdue, _AGEING_FIELDS, False),
    ("complaint", "response-overdue"): (response_overdue, _AGEING_FIELDS, False),
    ("complaint", "escalated"): (escalated_ageing, _AGEING_FIELDS, False),
    ("complaint", "repeat-clients"): (
        repeat_complaint_clients,
        ("min_count", "from_date", "to_date", "branch", "limit"),
        False,
    ),
    ("complaint", "branch-summary"): (
        branch_complaint_summary,
        ("as_of", "from_date", "to_date"),
        False,
    ),
    ("complaint", "category-summary"): (
        category_complaint_summary,
        ("from_date", "to_date", "branch"),
        False,
    ),
    ("complaint", "severity-summary"): (
        severity_complaint_summary,
        ("from_date", "to_date", "branch"),
        False,
    ),
    ("complaint", "sla-summary"): (
        complaint_sla_summary,
        ("from_date", "to_date"),
        False,
    ),
    ("complaint", "assignee-workload"): (
        complaint_assignee_workload,
        ("as_of", "branch", "limit"),
        False,
    ),
    ("feedback", "record"): (
        record_feedback,
        (
            "owner_id",
            "animal_id",
            "rating",
            "nps",
            "comment",
            "visit_reference",
            "source",
            "submitted_at",
            "branch",
        ),
        True,
    ),
    ("feedback", "list"): (
        list_feedback,
        (
            "owner_id",
            "animal_id",
            "source",
            "min_rating",
            "from_date",
            "to_date",
            "branch",
            "limit",
        ),
        False,
    ),
    ("feedback", "show"): (get_feedback, ("survey_id",), False),
    ("feedback", "branch-summary"): (
        branch_feedback_summary,
        ("from_date", "to_date"),
        False,
    ),
    ("feedback", "source-summary"): (
        source_feedback_summary,
        ("from_date", "to_date", "branch"),
        False,
    ),
    ("feedback", "detractors"): (
        detractor_feedback,
        ("from_date", "to_date", "branch", "limit"),
        False,
    ),
    ("feedback", "distribution"): (
        branch_feedback_distribution,
        ("from_date", "to_date"),
        False,
    ),
}

_RENAMES = {
    ("complaint", "assign"): {"staff_id": "assigned_to"},
    ("feedback", "record"): {"nps": "nps_score"},
}

handle = table_handler(_SPECS, _RENAMES)
