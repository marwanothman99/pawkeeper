"""CLI surface for reproduction and breeding; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.breeding import (
    MATING_METHODS,
    list_heat_cycles,
    list_matings,
    record_heat_cycle,
    record_mating,
)
from vetora.breeding_litters import (
    NEONATE_SEXES,
    NEONATE_STATUSES,
    add_neonate,
    get_litter,
    list_litters,
    list_neonates,
    record_litter,
)
from vetora.breeding_pregnancy import (
    CHECK_METHODS,
    CHECK_RESULTS,
    due_pregnancies,
    list_pregnancy_checks,
    record_pregnancy_check,
)
from vetora.breeding_reporting import breeding_summary
from vetora.cli_dispatch import (
    Spec,
    add_animal_argument,
    add_as_of_argument,
    add_date_argument,
    add_group,
    add_limit_argument,
    add_status_argument,
    table_handler,
)


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    cycle = add_group(commands, "heat-cycle", "recorded heat cycles")
    record = cycle.add_parser("record", help="record a heat cycle")
    add_animal_argument(record, required=True)
    add_date_argument(record, "--started-on", required=True)
    add_date_argument(record, "--ended-on")
    record.add_argument("--signs")
    record.add_argument("--recorded-by", type=int, required=True, help="staff id")
    listing = cycle.add_parser("list", help="list heat cycles, oldest first")
    add_animal_argument(listing)
    add_limit_argument(listing)

    mating = add_group(commands, "mating", "matings and inseminations")
    record = mating.add_parser("record", help="record a mating or insemination")
    record.add_argument("--female-id", type=int, required=True)
    record.add_argument("--male-id", type=int)
    record.add_argument("--external-sire", help="outside sire name (insemination)")
    record.add_argument("--method", choices=MATING_METHODS, required=True)
    add_date_argument(record, "--mated-on", required=True)
    record.add_argument("--performed-by", type=int, required=True, help="staff id")
    record.add_argument("--notes")
    listing = mating.add_parser("list", help="list matings, oldest first")
    listing.add_argument("--female-id", type=int)
    listing.add_argument("--male-id", type=int)
    listing.add_argument("--method", choices=MATING_METHODS)
    add_limit_argument(listing)

    check = add_group(commands, "pregnancy-check", "pregnancy examinations")
    record = check.add_parser("record", help="record a pregnancy check")
    add_animal_argument(record, required=True)
    record.add_argument("--mating-id", type=int)
    add_date_argument(record, "--checked-on", required=True)
    record.add_argument("--method", choices=CHECK_METHODS, required=True)
    record.add_argument("--result", choices=CHECK_RESULTS, required=True)
    add_date_argument(record, "--estimated-due-on")
    record.add_argument("--foetus-count", type=int)
    record.add_argument("--checked-by", type=int, required=True, help="veterinarian staff id")
    listing = check.add_parser("list", help="list pregnancy checks, oldest first")
    add_animal_argument(listing)
    listing.add_argument("--result", choices=CHECK_RESULTS)
    add_limit_argument(listing)
    due = check.add_parser("due", help="pregnancies due soon or overdue")
    add_as_of_argument(due)
    due.add_argument("--within-days", type=int, default=14)
    add_limit_argument(due)

    litter = add_group(commands, "litter", "litters whelped or queened")
    record = litter.add_parser("record", help="record a litter")
    record.add_argument("--mother-id", type=int, required=True)
    record.add_argument("--mating-id", type=int)
    add_date_argument(record, "--born-on", required=True)
    record.add_argument("--total-born", type=int, required=True)
    record.add_argument("--born-alive", type=int, required=True)
    record.add_argument("--stillborn", type=int, required=True)
    record.add_argument("--complications")
    record.add_argument("--attended-by", type=int, required=True, help="staff id")
    listing = litter.add_parser("list", help="list litters, oldest first")
    listing.add_argument("--mother-id", type=int)
    add_limit_argument(listing)
    show = litter.add_parser("show", help="show one litter")
    show.add_argument("litter_id", type=int)

    neonate = add_group(commands, "neonate", "individual offspring records")
    add = neonate.add_parser("add", help="record one neonate of a litter")
    add.add_argument("--litter-id", type=int, required=True)
    add_animal_argument(add)
    add.add_argument("--sex", choices=NEONATE_SEXES, default="unknown")
    add_status_argument(add, NEONATE_STATUSES, default="alive")
    add.add_argument("--birth-weight-grams", type=int)
    add.add_argument("--notes")
    listing = neonate.add_parser("list", help="list a litter's neonates")
    listing.add_argument("--litter-id", type=int, required=True)
    add_status_argument(listing, NEONATE_STATUSES)
    add_limit_argument(listing)

    breeding = add_group(commands, "breeding", "breeding summaries")
    summary = breeding.add_parser("summary", help="one animal's breeding summary")
    add_animal_argument(summary, required=True)


_SPECS: dict[tuple[str, str], Spec] = {
    ("heat-cycle", "record"): (
        record_heat_cycle,
        ("animal_id", "started_on", "ended_on", "signs", "recorded_by"),
        True,
    ),
    ("heat-cycle", "list"): (list_heat_cycles, ("animal_id", "limit"), False),
    ("mating", "record"): (
        record_mating,
        (
            "female_id",
            "male_id",
            "external_sire",
            "method",
            "mated_on",
            "performed_by",
            "notes",
        ),
        True,
    ),
    ("mating", "list"): (
        list_matings,
        ("female_id", "male_id", "method", "limit"),
        False,
    ),
    ("pregnancy-check", "record"): (
        record_pregnancy_check,
        (
            "animal_id",
            "mating_id",
            "checked_on",
            "method",
            "result",
            "estimated_due_on",
            "foetus_count",
            "checked_by",
        ),
        True,
    ),
    ("pregnancy-check", "list"): (
        list_pregnancy_checks,
        ("animal_id", "result", "limit"),
        False,
    ),
    ("pregnancy-check", "due"): (
        due_pregnancies,
        ("as_of", "within_days", "limit"),
        False,
    ),
    ("litter", "record"): (
        record_litter,
        (
            "mother_id",
            "mating_id",
            "born_on",
            "total_born",
            "born_alive",
            "stillborn",
            "complications",
            "attended_by",
        ),
        True,
    ),
    ("litter", "list"): (list_litters, ("mother_id", "limit"), False),
    ("litter", "show"): (get_litter, ("litter_id",), False),
    ("neonate", "add"): (
        add_neonate,
        ("litter_id", "animal_id", "sex", "status", "birth_weight_grams", "notes"),
        True,
    ),
    ("neonate", "list"): (list_neonates, ("litter_id", "status", "limit"), False),
    ("breeding", "summary"): (breeding_summary, ("animal_id",), False),
}

handle = table_handler(_SPECS)
