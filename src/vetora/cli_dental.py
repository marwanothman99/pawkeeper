"""CLI surface for dental charts, findings and treatments; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_dispatch import (
    Spec,
    add_as_of_argument,
    add_group,
    add_limit_argument,
    dispatch_table,
)
from vetora.dental import (
    FINDINGS,
    add_tooth_finding,
    create_dental_chart,
    dental_chart_detail,
    list_dental_charts,
    list_tooth_findings,
)
from vetora.dental_reporting import dental_summary, overdue_dental_treatments
from vetora.dental_treatments import (
    PROCEDURES,
    TREATMENT_STATUSES,
    change_dental_treatment_status,
    list_dental_treatments,
    plan_dental_treatment,
)
from vetora.store import Store


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    chart = add_group(commands, "dental-chart", "dental examinations and overall grades")
    add = chart.add_parser("add", help="chart an animal's mouth")
    add.add_argument("--animal-id", type=int, required=True)
    add.add_argument("--examined-by", type=int, required=True, help="veterinarian staff id")
    add.add_argument("--examined-on", required=True, help="YYYY-MM-DD")
    add.add_argument("--overall-grade", type=int, required=True, help="0-4")
    add.add_argument("--visit-id", type=int)
    add.add_argument("--notes")
    show = chart.add_parser("show", help="show one chart with its tooth findings")
    show.add_argument("chart_id", type=int)
    listing = chart.add_parser("list", help="list dental charts, newest first")
    listing.add_argument("--animal-id", type=int)
    listing.add_argument("--examined-by", type=int)
    add_limit_argument(listing)

    finding = add_group(commands, "tooth-finding", "per-tooth findings on a dental chart")
    add = finding.add_parser("add", help="record one tooth's finding on a chart")
    add.add_argument("--chart-id", type=int, required=True)
    add.add_argument("--tooth-code", required=True, help="Triadan code, e.g. 104")
    add.add_argument("--finding", choices=FINDINGS, required=True)
    add.add_argument("--severity", type=int, default=0, help="0-3")
    add.add_argument("--note")
    listing = finding.add_parser("list", help="list a chart's tooth findings")
    listing.add_argument("--chart-id", type=int, required=True)

    treatment = add_group(commands, "dental-treatment", "planned dental work and its lifecycle")
    plan = treatment.add_parser("plan", help="plan a dental treatment")
    plan.add_argument("--animal-id", type=int, required=True)
    plan.add_argument("--procedure", choices=PROCEDURES, required=True)
    plan.add_argument("--planned-on", required=True, help="YYYY-MM-DD")
    plan.add_argument("--chart-id", type=int)
    plan.add_argument("--tooth-code", help="Triadan code, e.g. 104")
    plan.add_argument("--price-code")
    plan.add_argument("--notes")
    listing = treatment.add_parser("list", help="list dental treatments")
    listing.add_argument("--animal-id", type=int)
    listing.add_argument("--status", choices=TREATMENT_STATUSES)
    listing.add_argument("--procedure", choices=PROCEDURES)
    add_limit_argument(listing)
    schedule = treatment.add_parser("schedule", help="schedule a planned treatment")
    schedule.add_argument("treatment_id", type=int)
    schedule.add_argument("--planned-on", help="YYYY-MM-DD (default: as planned)")
    done = treatment.add_parser("done", help="mark a treatment done")
    done.add_argument("treatment_id", type=int)
    done.add_argument("--performed-by", type=int, required=True, help="veterinarian staff id")
    done.add_argument("--done-on", help="YYYY-MM-DD (default today, UTC)")
    done.add_argument(
        "--anaesthesia-case-id",
        type=int,
        help="discharged surgery case; required for extraction/root_canal/crown",
    )
    cancel = treatment.add_parser("cancel", help="cancel a pending treatment")
    cancel.add_argument("treatment_id", type=int)
    overdue = treatment.add_parser("overdue", help="pending treatments past their planned date")
    add_as_of_argument(overdue)
    add_limit_argument(overdue)
    summary = treatment.add_parser("summary", help="one animal's dental position")
    summary.add_argument("--animal-id", type=int, required=True)
    add_as_of_argument(summary)


_SPECS: dict[tuple[str, str], Spec] = {
    ("dental-chart", "add"): (
        create_dental_chart,
        ("animal_id", "examined_by", "examined_on", "overall_grade", "visit_id", "notes"),
        True,
    ),
    ("dental-chart", "show"): (dental_chart_detail, ("chart_id",), False),
    ("dental-chart", "list"): (
        list_dental_charts,
        ("animal_id", "examined_by", "limit"),
        False,
    ),
    ("tooth-finding", "add"): (
        add_tooth_finding,
        ("chart_id", "tooth_code", "finding", "severity", "note"),
        True,
    ),
    ("tooth-finding", "list"): (list_tooth_findings, ("chart_id",), False),
    ("dental-treatment", "plan"): (
        plan_dental_treatment,
        ("animal_id", "procedure", "planned_on", "chart_id", "tooth_code", "price_code", "notes"),
        True,
    ),
    ("dental-treatment", "list"): (
        list_dental_treatments,
        ("animal_id", "status", "procedure", "limit"),
        False,
    ),
    **{
        ("dental-treatment", verb): (
            change_dental_treatment_status,
            fields,
            True,
            {"new_status": status},
        )
        for verb, fields, status in (
            ("schedule", ("treatment_id", "planned_on"), "scheduled"),
            (
                "done",
                ("treatment_id", "performed_by", "done_on", "anaesthesia_case_id"),
                "done",
            ),
            ("cancel", ("treatment_id",), "cancelled"),
        )
    },
    ("dental-treatment", "overdue"): (overdue_dental_treatments, ("as_of", "limit"), False),
    ("dental-treatment", "summary"): (dental_summary, ("animal_id", "as_of"), False),
}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    return dispatch_table(store, args, _SPECS)
