"""CLI surface for clinical incident reporting; parsing only."""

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
    add_period_arguments,
    add_status_argument,
    table_handler,
)
from vetora.incident_reporting import (
    branch_incident_summary,
    harm_incident_summary,
    incident_action_owner_workload,
    incident_review_timeliness,
    overdue_incident_actions,
    type_incident_summary,
    unreviewed_incidents,
)
from vetora.incidents import (
    HARM_LEVELS,
    INCIDENT_TYPES,
    STATUSES,
    add_incident_action,
    complete_incident_action,
    complete_incident_actions,
    get_incident,
    get_incident_action,
    list_incident_actions,
    list_incidents,
    report_incident,
    review_incident,
)


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    incident = add_group(commands, "incident", "clinical incident reporting")
    report = incident.add_parser("report", help="report a clinical safety incident")
    report.add_argument("--reported-by", type=int, required=True, help="staff id")
    report.add_argument("--type", dest="incident_type", choices=INCIDENT_TYPES, required=True)
    report.add_argument("--harm", dest="harm_level", choices=HARM_LEVELS, required=True)
    report.add_argument("--description", required=True)
    report.add_argument("--contributing-factors")
    add_animal_argument(report)
    add_instant_argument(report, "--occurred-at")
    add_branch_option(report)
    listing = incident.add_parser("list", help="list incidents, oldest first")
    add_status_argument(listing, STATUSES)
    listing.add_argument("--type", dest="incident_type", choices=INCIDENT_TYPES)
    listing.add_argument("--harm", dest="harm_level", choices=HARM_LEVELS)
    add_animal_argument(listing)
    listing.add_argument("--reported-by", type=int)
    add_branch_option(listing, only=True)
    add_limit_argument(listing)
    show = incident.add_parser("show", help="show one incident report")
    add_id_argument(show, "incident_id")
    review = incident.add_parser("review", help="review an open incident")
    add_id_argument(review, "incident_id")
    review.add_argument("--reviewer-id", type=int, required=True)
    review.add_argument("--notes", dest="review_notes")
    add_instant_argument(review, "--at")
    complete = incident.add_parser("complete", help="sign a reviewed incident's actions complete")
    add_id_argument(complete, "incident_id")
    action_add = incident.add_parser("action-add", help="agree a corrective action")
    add_id_argument(action_add, "incident_id")
    action_add.add_argument("--action", dest="action_text", required=True)
    action_add.add_argument("--owner-id", type=int, required=True, help="staff id")
    add_date_argument(action_add, "--due-on", required=True)
    actions = incident.add_parser("action-list", help="list corrective actions")
    actions.add_argument("--incident-id", type=int)
    actions.add_argument("--owner-id", type=int)
    add_status_argument(actions, ("open", "completed"))
    add_limit_argument(actions)
    action_show = incident.add_parser("action-show", help="show one corrective action")
    action_show.add_argument("action_id", type=int)
    action_complete = incident.add_parser("action-complete", help="mark an action done")
    action_complete.add_argument("action_id", type=int)
    add_date_argument(action_complete, "--completed-on")
    overdue = incident.add_parser("overdue-actions", help="actions past their due date")
    add_as_of_argument(overdue)
    overdue.add_argument("--owner-id", type=int)
    add_branch_option(overdue, only=True)
    add_limit_argument(overdue)
    unreviewed = incident.add_parser("unreviewed", help="incidents awaiting review")
    unreviewed.add_argument("--min-days", type=int, default=7)
    add_as_of_argument(unreviewed)
    add_branch_option(unreviewed, only=True)
    add_limit_argument(unreviewed)
    harm = incident.add_parser("harm-summary", help="incidents per harm level")
    add_period_arguments(harm)
    add_branch_option(harm, only=True)
    by_type = incident.add_parser("type-summary", help="incidents per type")
    add_period_arguments(by_type)
    add_branch_option(by_type, only=True)
    branch_summary = incident.add_parser(
        "branch-summary", help="incidents and stale work per branch"
    )
    add_as_of_argument(branch_summary)
    action_workload = incident.add_parser(
        "action-workload", help="corrective-action load per owner"
    )
    add_as_of_argument(action_workload)
    add_branch_option(action_workload, only=True)
    add_limit_argument(action_workload)
    timeliness = incident.add_parser("review-timeliness", help="review promptness per branch")
    add_period_arguments(timeliness)


_SPECS: dict[tuple[str, str], Spec] = {
    ("incident", "report"): (
        report_incident,
        (
            "reported_by",
            "incident_type",
            "harm_level",
            "description",
            "contributing_factors",
            "animal_id",
            "occurred_at",
            "branch",
        ),
        True,
    ),
    ("incident", "list"): (
        list_incidents,
        ("status", "incident_type", "harm_level", "animal_id", "reported_by", "branch", "limit"),
        False,
    ),
    ("incident", "show"): (get_incident, ("incident_id",), False),
    ("incident", "review"): (
        review_incident,
        ("incident_id", "reviewer_id", "review_notes", "at"),
        True,
    ),
    ("incident", "complete"): (complete_incident_actions, ("incident_id",), True),
    ("incident", "action-add"): (
        add_incident_action,
        ("incident_id", "action_text", "owner_id", "due_on"),
        True,
    ),
    ("incident", "action-list"): (
        list_incident_actions,
        ("incident_id", "owner_id", "status", "limit"),
        False,
    ),
    ("incident", "action-show"): (get_incident_action, ("action_id",), False),
    ("incident", "action-complete"): (
        complete_incident_action,
        ("action_id", "completed_on"),
        True,
    ),
    ("incident", "overdue-actions"): (
        overdue_incident_actions,
        ("as_of", "owner_id", "branch", "limit"),
        False,
    ),
    ("incident", "unreviewed"): (
        unreviewed_incidents,
        ("min_days", "as_of", "branch", "limit"),
        False,
    ),
    ("incident", "harm-summary"): (
        harm_incident_summary,
        ("from_date", "to_date", "branch"),
        False,
    ),
    ("incident", "type-summary"): (
        type_incident_summary,
        ("from_date", "to_date", "branch"),
        False,
    ),
    ("incident", "branch-summary"): (branch_incident_summary, ("as_of",), False),
    ("incident", "action-workload"): (
        incident_action_owner_workload,
        ("as_of", "branch", "limit"),
        False,
    ),
    ("incident", "review-timeliness"): (
        incident_review_timeliness,
        ("from_date", "to_date"),
        False,
    ),
}

_RENAMES = {
    ("incident", "action-add"): {"action_text": "action", "owner_id": "owner_staff_id"},
    ("incident", "action-list"): {"owner_id": "owner_staff_id"},
    ("incident", "overdue-actions"): {"owner_id": "owner_staff_id"},
}

handle = table_handler(_SPECS, _RENAMES)
