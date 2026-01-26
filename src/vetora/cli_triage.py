"""CLI surface for emergency triage and critical care; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_dispatch import (
    Spec,
    add_animal_argument,
    add_group,
    add_id_verbs,
    add_instant_argument,
    add_limit_argument,
    add_period_arguments,
    add_status_argument,
    table_handler,
)
from vetora.critical_care import CHART_STATUSES, close_chart, list_charts, start_chart
from vetora.critical_care_observations import list_observations, record_observation
from vetora.critical_care_reporting import (
    branch_summary,
    chart_detail,
    chart_trend,
    observations_overdue,
)
from vetora.triage import (
    DISPOSITIONS,
    LATER_DISPOSITIONS,
    MUCOUS_MEMBRANES,
    assess_triage,
    get_assessment,
)
from vetora.triage_lifecycle import list_assessments, set_disposition
from vetora.triage_reporting import category_summary, reassessment_overdue
from vetora.validation import MENTATIONS


def _add_as_of_instant(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--as-of", help="ISO-8601 instant (default now)")
    parser.add_argument("--branch", help="branch code")
    add_limit_argument(parser)


def _add_vitals(parser: argparse.ArgumentParser, *, triage: bool) -> None:
    parser.add_argument("--heart-rate", type=int)
    parser.add_argument("--respiratory-rate", type=int)
    parser.add_argument("--temperature-c", help="degrees C, e.g. 38.5")
    if triage:
        parser.add_argument("--mucous-membrane", choices=MUCOUS_MEMBRANES)
        parser.add_argument("--crt-seconds", help="capillary refill time, e.g. 1.5")
    else:
        parser.add_argument("--spo2-percent", type=int)
        parser.add_argument("--systolic-bp", type=int)
        parser.add_argument("--diastolic-bp", type=int)
    parser.add_argument("--pain-score", type=int, help="0-10")
    parser.add_argument("--mentation", choices=MENTATIONS)
    parser.add_argument("--notes")


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    triage = add_group(commands, "triage", "emergency triage assessments")
    assess = triage.add_parser("assess", help="assess an animal at the door")
    add_animal_argument(assess, required=True)
    assess.add_argument("--assessed-by", type=int, required=True, help="staff id")
    assess.add_argument("--presenting-complaint", required=True)
    assess.add_argument("--category", type=int, required=True, help="1 red to 5 blue")
    assess.add_argument("--branch", help="branch code (default: assessor's home branch)")
    add_instant_argument(assess, "--assessed-at")
    _add_vitals(assess, triage=True)
    assess.add_argument("--disposition", choices=DISPOSITIONS)
    assess.add_argument("--admission-id", type=int, help="admission an admit disposition led to")
    assess.add_argument("--cause", help="cause of death (dead on arrival only)")
    listing = triage.add_parser("list", help="list triage assessments, sickest first")
    add_animal_argument(listing)
    listing.add_argument("--branch", help="branch code")
    listing.add_argument("--category", type=int, help="1 red to 5 blue")
    listing.add_argument("--disposition", choices=DISPOSITIONS)
    listing.add_argument("--pending-only", action="store_true", help="undispositioned only")
    add_limit_argument(listing)
    verbs = add_id_verbs(
        triage, ("show", "disposition"), id_dest="assessment_id", noun="triage assessment"
    )
    verbs["disposition"].add_argument("--disposition", choices=LATER_DISPOSITIONS, required=True)
    add_instant_argument(verbs["disposition"], "--disposition-at")
    verbs["disposition"].add_argument("--admission-id", type=int)
    overdue = triage.add_parser(
        "reassessment-overdue", help="undispositioned past the category target"
    )
    _add_as_of_instant(overdue)
    summary = triage.add_parser("summary", help="assessments per category, zeroes included")
    add_period_arguments(summary)

    care = add_group(commands, "critical-care", "critical-care monitoring charts")
    start = care.add_parser("chart-start", help="start a monitoring chart")
    add_animal_argument(start)
    start.add_argument("--admission-id", type=int)
    start.add_argument("--started-by", type=int, required=True, help="staff id")
    start.add_argument("--interval-minutes", type=int, required=True, help="5-1440")
    start.add_argument("--branch", help="branch code (default: admission or starter's branch)")
    add_instant_argument(start, "--started-at")
    start.add_argument("--notes")
    charts = care.add_parser("chart-list", help="list monitoring charts, active first")
    add_animal_argument(charts)
    charts.add_argument("--admission-id", type=int)
    charts.add_argument("--branch", help="branch code")
    add_status_argument(charts, CHART_STATUSES)
    add_limit_argument(charts)
    chart_verbs = add_id_verbs(
        care,
        ("chart-show", "chart-close", "observe", "observations", "trend"),
        id_dest="chart_id",
        noun="monitoring chart",
    )
    close = chart_verbs["chart-close"]
    close.add_argument("--closed-by", type=int, required=True, help="staff id")
    close.add_argument("--reason", required=True)
    add_instant_argument(close, "--closed-at")
    observe = chart_verbs["observe"]
    observe.add_argument("--observer-id", type=int, required=True, help="staff id")
    add_instant_argument(observe, "--observed-at")
    _add_vitals(observe, triage=False)
    add_limit_argument(chart_verbs["observations"])
    care_overdue = care.add_parser("overdue", help="active charts past their interval")
    _add_as_of_instant(care_overdue)
    care_summary = care.add_parser("summary", help="charts per branch, zeroes included")
    care_summary.add_argument("--as-of", help="ISO-8601 instant (default now)")


_SPECS: dict[tuple[str, str], Spec] = {
    ("triage", "assess"): (
        assess_triage,
        (
            "animal_id",
            "assessed_by",
            "presenting_complaint",
            "category",
            "branch",
            "assessed_at",
            "heart_rate",
            "respiratory_rate",
            "temperature_c",
            "mucous_membrane",
            "crt_seconds",
            "pain_score",
            "mentation",
            "disposition",
            "admission_id",
            "cause",
            "notes",
        ),
        True,
    ),
    ("triage", "list"): (
        list_assessments,
        ("animal_id", "branch", "category", "disposition", "pending_only", "limit"),
        False,
    ),
    ("triage", "show"): (get_assessment, ("assessment_id",), False),
    ("triage", "disposition"): (
        set_disposition,
        ("assessment_id", "disposition", "disposition_at", "admission_id"),
        True,
    ),
    ("triage", "reassessment-overdue"): (
        reassessment_overdue,
        ("as_of", "branch", "limit"),
        False,
    ),
    ("triage", "summary"): (category_summary, ("from_date", "to_date"), False),
    ("critical-care", "chart-start"): (
        start_chart,
        (
            "animal_id",
            "admission_id",
            "started_by",
            "interval_minutes",
            "branch",
            "started_at",
            "notes",
        ),
        True,
    ),
    ("critical-care", "chart-list"): (
        list_charts,
        ("animal_id", "admission_id", "branch", "status", "limit"),
        False,
    ),
    ("critical-care", "chart-show"): (chart_detail, ("chart_id",), False),
    ("critical-care", "chart-close"): (
        close_chart,
        ("chart_id", "closed_by", "reason", "closed_at"),
        True,
    ),
    ("critical-care", "observe"): (
        record_observation,
        (
            "chart_id",
            "observer_id",
            "observed_at",
            "heart_rate",
            "respiratory_rate",
            "temperature_c",
            "spo2_percent",
            "systolic_bp",
            "diastolic_bp",
            "pain_score",
            "mentation",
            "notes",
        ),
        True,
    ),
    ("critical-care", "observations"): (list_observations, ("chart_id", "limit"), False),
    ("critical-care", "trend"): (chart_trend, ("chart_id",), False),
    ("critical-care", "overdue"): (observations_overdue, ("as_of", "branch", "limit"), False),
    ("critical-care", "summary"): (branch_summary, ("as_of",), False),
}

handle = table_handler(_SPECS)
