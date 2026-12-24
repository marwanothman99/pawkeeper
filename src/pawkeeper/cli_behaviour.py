"""CLI surface for behaviour and training; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from pawkeeper.behaviour import (
    ASSESSMENT_CONTEXTS,
    DIMENSIONS,
    assessment_trend,
    list_assessments,
    record_assessment,
)
from pawkeeper.behaviour_incidents import (
    INCIDENT_KINDS,
    get_incident,
    list_incidents,
    report_incident,
    resolve_incident,
)
from pawkeeper.behaviour_progress import training_progress
from pawkeeper.behaviour_training import (
    PLAN_STATUSES,
    TRAINING_METHODS,
    change_training_plan_status,
    create_training_plan,
    get_training_plan,
    list_training_plans,
    list_training_sessions,
    log_training_session,
    overdue_training_plans,
)
from pawkeeper.cli_dispatch import (
    Spec,
    add_animal_argument,
    add_as_of_argument,
    add_date_argument,
    add_group,
    add_id_verbs,
    add_instant_argument,
    add_limit_argument,
    add_status_argument,
    status_specs,
    table_handler,
)

_PLAN_VERBS = {
    "pause": "paused",
    "resume": "active",
    "complete": "completed",
    "cancel": "cancelled",
}


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    assessment = add_group(commands, "behaviour-assessment", "behaviour dimension scores")
    record = assessment.add_parser("record", help="record a behaviour assessment")
    add_animal_argument(record, required=True)
    record.add_argument("--assessed-by", type=int, required=True, help="staff id")
    add_date_argument(record, "--assessed-on", required=True)
    record.add_argument("--context", choices=ASSESSMENT_CONTEXTS, required=True)
    for dimension in DIMENSIONS:
        record.add_argument(f"--{dimension}", type=int, required=True, help="score 0-5")
    record.add_argument("--notes")
    listing = assessment.add_parser("list", help="list behaviour assessments, oldest first")
    add_animal_argument(listing)
    listing.add_argument("--context", choices=ASSESSMENT_CONTEXTS)
    add_limit_argument(listing)
    trend = assessment.add_parser("trend", help="per-dimension trend for one animal")
    add_animal_argument(trend, required=True)
    trend.add_argument("--context", choices=ASSESSMENT_CONTEXTS)

    plan = add_group(commands, "training-plan", "training goals, methods and reviews")
    add = plan.add_parser("add", help="start a training plan")
    add_animal_argument(add, required=True)
    add.add_argument("--trainer-id", type=int, required=True, help="staff id")
    add.add_argument("--goal", required=True)
    add.add_argument("--method", choices=TRAINING_METHODS, required=True)
    add_date_argument(add, "--starts-on", required=True)
    add_date_argument(add, "--review-on", required=True)
    listing = plan.add_parser("list", help="list training plans, start date first")
    add_animal_argument(listing)
    add_status_argument(listing, PLAN_STATUSES)
    listing.add_argument("--trainer-id", type=int)
    add_limit_argument(listing)
    show = plan.add_parser("show", help="show one training plan")
    show.add_argument("plan_id", type=int)
    add_id_verbs(plan, tuple(_PLAN_VERBS), id_dest="plan_id", noun="training plan")
    overdue = plan.add_parser("overdue", help="open plans whose review date has arrived")
    add_as_of_argument(overdue)
    add_limit_argument(overdue)
    progress = plan.add_parser("progress", help="first-three vs last-three and slope")
    progress.add_argument("plan_id", type=int)

    session = add_group(commands, "training-session", "training session logs")
    log = session.add_parser("log", help="log one training session")
    log.add_argument("--plan-id", type=int, required=True)
    add_date_argument(log, "--session-on", required=True)
    log.add_argument("--duration-minutes", type=int, required=True, help="5-240")
    log.add_argument("--location")
    log.add_argument("--exercises", required=True)
    log.add_argument("--score", type=int, required=True, help="score 0-10")
    log.add_argument("--trainer-id", type=int, required=True, help="staff id")
    log.add_argument("--notes")
    listing = session.add_parser("list", help="list a plan's sessions, oldest first")
    listing.add_argument("--plan-id", type=int, required=True)
    add_limit_argument(listing)

    incident = add_group(commands, "behaviour-incident", "behaviour incidents and follow-up")
    report = incident.add_parser("report", help="report a behaviour incident")
    add_animal_argument(report, required=True)
    add_instant_argument(report, "--occurred-at", required=True)
    report.add_argument("--kind", choices=INCIDENT_KINDS, required=True)
    report.add_argument("--severity", type=int, required=True, help="severity 1-5")
    report.add_argument("--context")
    report.add_argument("--reported-by", type=int, required=True, help="staff id")
    report.add_argument(
        "--follow-up",
        action="store_true",
        dest="follow_up_required",
        help="follow-up required (mandatory at severity 4-5)",
    )
    listing = incident.add_parser("list", help="list behaviour incidents, oldest first")
    add_animal_argument(listing)
    listing.add_argument("--kind", choices=INCIDENT_KINDS)
    listing.add_argument("--open-only", action="store_true")
    add_limit_argument(listing)
    show = incident.add_parser("show", help="show one behaviour incident")
    show.add_argument("incident_id", type=int)
    resolve = incident.add_parser("resolve", help="resolve a behaviour incident")
    resolve.add_argument("incident_id", type=int)
    resolve.add_argument("--resolved-by", type=int, required=True, help="staff id")
    add_instant_argument(resolve, "--at")
    resolve.add_argument("--resolution")


_SPECS: dict[tuple[str, str], Spec] = {
    ("behaviour-assessment", "record"): (
        record_assessment,
        (
            "animal_id",
            "assessed_by",
            "assessed_on",
            "context",
            "fear",
            "aggression",
            "anxiety",
            "sociability",
            "handling",
            "notes",
        ),
        True,
    ),
    ("behaviour-assessment", "list"): (
        list_assessments,
        ("animal_id", "context", "limit"),
        False,
    ),
    ("behaviour-assessment", "trend"): (
        assessment_trend,
        ("animal_id", "context"),
        False,
    ),
    ("training-plan", "add"): (
        create_training_plan,
        ("animal_id", "trainer_id", "goal", "method", "starts_on", "review_on"),
        True,
    ),
    ("training-plan", "list"): (
        list_training_plans,
        ("animal_id", "status", "trainer_id", "limit"),
        False,
    ),
    ("training-plan", "show"): (get_training_plan, ("plan_id",), False),
    ("training-plan", "overdue"): (overdue_training_plans, ("as_of", "limit"), False),
    ("training-plan", "progress"): (training_progress, ("plan_id",), False),
    **status_specs("training-plan", _PLAN_VERBS, change_training_plan_status, ("plan_id",)),
    ("training-session", "log"): (
        log_training_session,
        (
            "plan_id",
            "session_on",
            "duration_minutes",
            "location",
            "exercises",
            "score",
            "trainer_id",
            "notes",
        ),
        True,
    ),
    ("training-session", "list"): (list_training_sessions, ("plan_id", "limit"), False),
    ("behaviour-incident", "report"): (
        report_incident,
        (
            "animal_id",
            "occurred_at",
            "kind",
            "severity",
            "context",
            "reported_by",
            "follow_up_required",
        ),
        True,
    ),
    ("behaviour-incident", "list"): (
        list_incidents,
        ("animal_id", "kind", "open_only", "limit"),
        False,
    ),
    ("behaviour-incident", "show"): (get_incident, ("incident_id",), False),
    ("behaviour-incident", "resolve"): (
        resolve_incident,
        ("incident_id", "resolved_by", "at", "resolution"),
        True,
    ),
}

# The score flags are the dimension names; the domain names them
# ``<dimension>_score`` so the record fields read unambiguously.
_RENAMES = {dimension: f"{dimension}_score" for dimension in DIMENSIONS}

handle = table_handler(_SPECS, extra_renames=_RENAMES)
