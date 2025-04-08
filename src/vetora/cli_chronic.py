"""CLI surface for chronic conditions and their management; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.chronic import (
    CONDITION_CODES,
    CONDITION_STATUSES,
    change_condition_status,
    conditions_review_due,
    create_condition,
    list_conditions,
    review_condition,
)
from vetora.chronic_adherence import adherence_report, log_adherence
from vetora.chronic_medication import (
    SCHEDULE_STATUSES,
    change_schedule_status,
    create_schedule,
    list_schedules,
)
from vetora.chronic_metrics import METRICS
from vetora.chronic_monitoring import (
    FLARE_SEVERITIES,
    READING_SOURCES,
    end_flare,
    list_flares,
    list_readings,
    record_reading,
    start_flare,
)
from vetora.chronic_reporting import chronic_summary, condition_detail
from vetora.cli_dispatch import (
    Spec,
    add_animal_argument,
    add_as_of_argument,
    add_date_argument,
    add_group,
    add_instant_argument,
    add_limit_argument,
    add_status_argument,
    dispatch_table,
)
from vetora.store import Store


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    condition = add_group(commands, "chronic-condition", "chronic disease registry and reviews")
    add = condition.add_parser("add", help="register a chronic condition")
    add_animal_argument(add, required=True)
    add.add_argument("--condition-code", choices=CONDITION_CODES, required=True)
    add.add_argument("--label", help="free label; required for 'other'")
    add_date_argument(add, "--diagnosed-on", required=True)
    add.add_argument("--diagnosed-by", type=int, required=True, help="veterinarian staff id")
    add.add_argument("--stage")
    add.add_argument("--target-metric", choices=METRICS)
    add.add_argument("--target-unit")
    add.add_argument("--target-low-milli", type=int, help="target low, value x 1000")
    add.add_argument("--target-high-milli", type=int, help="target high, value x 1000")
    add.add_argument("--review-interval-days", type=int, default=90)
    add_date_argument(add, "--next-review-on")
    add.add_argument("--notes")
    show = condition.add_parser("show", help="show one condition with readings and schedules")
    show.add_argument("condition_id", type=int)
    listing = condition.add_parser("list", help="list chronic conditions, review date first")
    add_animal_argument(listing)
    add_status_argument(listing, CONDITION_STATUSES)
    listing.add_argument("--condition-code", choices=CONDITION_CODES)
    add_limit_argument(listing)
    status = condition.add_parser("status", help="move active/remission/resolved")
    status.add_argument("condition_id", type=int)
    add_status_argument(status, CONDITION_STATUSES, required=True)
    status.add_argument("--reason", help="required when resolving")
    add_date_argument(status, "--on")
    review = condition.add_parser("review", help="record a review, advance the next date")
    review.add_argument("condition_id", type=int)
    add_date_argument(review, "--reviewed-on")
    due = condition.add_parser("review-due", help="open conditions whose review has arrived")
    add_as_of_argument(due)
    add_limit_argument(due)
    summary = condition.add_parser("summary", help="one animal's chronic-care position")
    add_animal_argument(summary, required=True)
    add_as_of_argument(summary)

    monitoring = add_group(commands, "monitoring", "monitoring readings for a condition")
    record = monitoring.add_parser("record", help="record one reading in milli-units")
    record.add_argument("--condition-id", type=int, required=True)
    record.add_argument("--metric", choices=METRICS, required=True)
    record.add_argument("--value-milli", type=int, required=True, help="value x 1000")
    record.add_argument("--unit", required=True)
    record.add_argument("--recorded-by", required=True)
    add_instant_argument(record, "--recorded-at")
    record.add_argument("--source", choices=READING_SOURCES, default="clinic")
    record.add_argument("--lab-order-id", type=int)
    listing = monitoring.add_parser("list", help="list a condition's readings, newest first")
    listing.add_argument("--condition-id", type=int, required=True)
    listing.add_argument("--metric", choices=METRICS)
    add_limit_argument(listing)

    schedule = add_group(commands, "medication-schedule", "prescribed medication schedules")
    add = schedule.add_parser("add", help="prescribe a medication schedule")
    add.add_argument("--condition-id", type=int, required=True)
    add.add_argument("--drug-name", required=True)
    add.add_argument("--dose-text", required=True, help="e.g. '2 units'")
    add.add_argument("--frequency-per-day", type=int, required=True, help="1-6")
    add_date_argument(add, "--starts-on", required=True)
    add_date_argument(add, "--ends-on")
    add.add_argument("--prescribed-by", type=int, required=True, help="veterinarian staff id")
    add.add_argument("--medicine-id", type=int)
    listing = schedule.add_parser("list", help="list a condition's medication schedules")
    listing.add_argument("--condition-id", type=int, required=True)
    add_status_argument(listing, SCHEDULE_STATUSES)
    add_limit_argument(listing)
    for verb, help_text in (
        ("pause", "pause an active schedule"),
        ("resume", "resume a paused schedule"),
        ("stop", "stop a schedule, closing its window"),
    ):
        step = schedule.add_parser(verb, help=help_text)
        step.add_argument("schedule_id", type=int)
        add_date_argument(step, "--on")

    adherence = add_group(commands, "adherence", "medication adherence logs and reports")
    log = adherence.add_parser("log", help="log one due day taken or missed")
    log.add_argument("--schedule-id", type=int, required=True)
    add_date_argument(log, "--due-on", required=True)
    taken = log.add_mutually_exclusive_group(required=True)
    taken.add_argument("--taken", action="store_true")
    taken.add_argument("--missed", action="store_false", dest="taken")
    log.add_argument("--recorded-by", required=True)
    log.add_argument("--note")
    report = adherence.add_parser("report", help="adherence percent and missed streak")
    report.add_argument("--schedule-id", type=int, required=True)
    add_date_argument(report, "--from-on")
    add_date_argument(report, "--to-on")

    flare = add_group(commands, "flare", "flare episodes for a condition")
    start = flare.add_parser("start", help="start a flare episode")
    start.add_argument("--condition-id", type=int, required=True)
    add_date_argument(start, "--started-on", required=True)
    start.add_argument("--severity", choices=FLARE_SEVERITIES, required=True)
    start.add_argument("--signs", required=True)
    start.add_argument("--recorded-by", required=True)
    start.add_argument("--treatment-notes")
    end = flare.add_parser("end", help="end an open flare episode")
    end.add_argument("flare_id", type=int)
    add_date_argument(end, "--ended-on", required=True)
    end.add_argument("--treatment-notes")
    listing = flare.add_parser("list", help="list a condition's flare episodes")
    listing.add_argument("--condition-id", type=int, required=True)
    add_limit_argument(listing)


_SPECS: dict[tuple[str, str], Spec] = {
    ("chronic-condition", "add"): (
        create_condition,
        (
            "animal_id",
            "condition_code",
            "label",
            "diagnosed_on",
            "diagnosed_by",
            "stage",
            "target_metric",
            "target_unit",
            "target_low_milli",
            "target_high_milli",
            "review_interval_days",
            "next_review_on",
            "notes",
        ),
        True,
    ),
    ("chronic-condition", "show"): (condition_detail, ("condition_id",), False),
    ("chronic-condition", "list"): (
        list_conditions,
        ("animal_id", "status", "condition_code", "limit"),
        False,
    ),
    ("chronic-condition", "status"): (
        change_condition_status,
        ("condition_id", "status", "reason", "on"),
        True,
    ),
    ("chronic-condition", "review"): (
        review_condition,
        ("condition_id", "reviewed_on"),
        True,
    ),
    ("chronic-condition", "review-due"): (conditions_review_due, ("as_of", "limit"), False),
    ("chronic-condition", "summary"): (chronic_summary, ("animal_id", "as_of"), False),
    ("monitoring", "record"): (
        record_reading,
        (
            "condition_id",
            "metric",
            "value_milli",
            "unit",
            "recorded_by",
            "recorded_at",
            "source",
            "lab_order_id",
        ),
        True,
    ),
    ("monitoring", "list"): (list_readings, ("condition_id", "metric", "limit"), False),
    ("medication-schedule", "add"): (
        create_schedule,
        (
            "condition_id",
            "drug_name",
            "dose_text",
            "frequency_per_day",
            "starts_on",
            "ends_on",
            "prescribed_by",
            "medicine_id",
        ),
        True,
    ),
    ("medication-schedule", "list"): (
        list_schedules,
        ("condition_id", "status", "limit"),
        False,
    ),
    **{
        ("medication-schedule", verb): (
            change_schedule_status,
            ("schedule_id", "on"),
            True,
            {"new_status": status},
        )
        for verb, status in (("pause", "paused"), ("resume", "active"), ("stop", "stopped"))
    },
    ("adherence", "log"): (
        log_adherence,
        ("schedule_id", "due_on", "taken", "recorded_by", "note"),
        True,
    ),
    ("adherence", "report"): (
        adherence_report,
        ("schedule_id", "from_on", "to_on"),
        False,
    ),
    ("flare", "start"): (
        start_flare,
        ("condition_id", "started_on", "severity", "signs", "recorded_by", "treatment_notes"),
        True,
    ),
    ("flare", "end"): (end_flare, ("flare_id", "ended_on", "treatment_notes"), True),
    ("flare", "list"): (list_flares, ("condition_id", "limit"), False),
}

_RENAMES = {("chronic-condition", "status"): {"status": "new_status"}}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    return dispatch_table(store, args, _SPECS, _RENAMES)
