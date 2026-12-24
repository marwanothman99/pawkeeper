"""CLI surface for inpatient hospitalisation; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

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
from pawkeeper.hospital import (
    ADMISSION_STATUSES,
    CAGE_KINDS,
    admit_animal,
    create_ward_cage,
    get_admission,
    list_admissions,
    list_ward_cages,
)
from pawkeeper.hospital_fluids import (
    FLUID_STATUSES,
    FLUID_TYPES,
    list_fluid_orders,
    start_fluid_order,
    stop_fluid_order,
)
from pawkeeper.hospital_lifecycle import (
    change_admission_status,
    discharge_admission,
    end_admission,
    get_discharge_summary,
)
from pawkeeper.hospital_observations import (
    APPETITES,
    list_observations,
    observation_trend,
    record_observation,
)
from pawkeeper.hospital_reporting import overdue_admissions, ward_census
from pawkeeper.validation import MENTATIONS


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    cage = add_group(commands, "ward-cage", "inpatient ward cages")
    add = cage.add_parser("add", help="create a ward cage")
    add.add_argument("--name", required=True)
    add.add_argument("--kind", choices=CAGE_KINDS, required=True)
    add.add_argument("--capacity", type=int, required=True)
    add.add_argument("--max-weight-grams", type=int)
    add.add_argument("--branch", help="branch code or id (default main)")
    add.add_argument("--inactive", action="store_false", dest="active")
    listing = cage.add_parser("list", help="list ward cages")
    listing.add_argument("--branch", help="branch code or id")
    listing.add_argument("--kind", choices=CAGE_KINDS)
    listing.add_argument("--active-only", action="store_true")
    census = cage.add_parser("census", help="capacity and occupancy per branch and kind")
    census.add_argument("--branch", help="branch code or id")

    admission = add_group(commands, "admission", "inpatient admissions")
    admit = admission.add_parser("admit", help="admit an animal to a ward cage")
    add_animal_argument(admit, required=True)
    admit.add_argument("--cage-id", type=int, required=True)
    admit.add_argument("--attending-vet-id", type=int, required=True, help="veterinarian staff id")
    admit.add_argument("--reason", required=True)
    admit.add_argument("--diagnosis")
    admit.add_argument("--contagious", action="store_true")
    add_instant_argument(admit, "--admitted-at")
    add_date_argument(admit, "--estimated-discharge-on")
    listing = admission.add_parser("list", help="list admissions, oldest first")
    add_animal_argument(listing)
    add_status_argument(listing, ADMISSION_STATUSES)
    listing.add_argument("--branch", help="branch code or id")
    add_limit_argument(listing)
    show = admission.add_parser("show", help="show one admission")
    show.add_argument("admission_id", type=int)
    status = admission.add_parser("status", help="mark an inpatient stable or critical")
    status.add_argument("admission_id", type=int)
    add_status_argument(status, ("stable", "critical"), required=True)
    discharge = admission.add_parser("discharge", help="discharge with a written summary")
    discharge.add_argument("admission_id", type=int)
    discharge.add_argument("--summary", required=True)
    discharge.add_argument("--discharged-by", type=int, required=True, help="veterinarian staff id")
    discharge.add_argument("--medications")
    add_date_argument(discharge, "--follow-up-on")
    add_instant_argument(discharge, "--at")
    exits = add_id_verbs(
        admission,
        ("transfer", "deceased"),
        id_dest="admission_id",
        noun="an admission",
        help_template="{verb} {noun} with a reason",
        reason="required",
    )
    for step in exits.values():
        add_instant_argument(step, "--at")
    overdue = admission.add_parser("overdue", help="open admissions past estimated discharge")
    add_as_of_argument(overdue)
    overdue.add_argument("--branch", help="branch code or id")
    add_limit_argument(overdue)

    observation = add_group(commands, "observation", "ward observation charts")
    record = observation.add_parser("record", help="record an observation chart")
    record.add_argument("--admission-id", type=int, required=True)
    record.add_argument("--recorded-by", type=int, required=True, help="staff id")
    add_instant_argument(record, "--recorded-at")
    record.add_argument("--temperature-c", help="degrees C, one decimal place")
    record.add_argument("--heart-rate", type=int)
    record.add_argument("--respiratory-rate", type=int)
    record.add_argument("--pain-score", type=int, help="0-10")
    record.add_argument("--appetite", choices=APPETITES)
    record.add_argument("--mentation", choices=MENTATIONS)
    record.add_argument("--notes")
    listing = observation.add_parser("list", help="list an admission's charts in order")
    listing.add_argument("--admission-id", type=int, required=True)
    add_limit_argument(listing)
    trend = observation.add_parser("trend", help="min/max/latest per charted metric")
    trend.add_argument("--admission-id", type=int, required=True)

    fluid = add_group(commands, "fluid-order", "fluid therapy orders")
    start = fluid.add_parser("start", help="start a fluid therapy order")
    start.add_argument("--admission-id", type=int, required=True)
    start.add_argument("--fluid-type", choices=FLUID_TYPES, required=True)
    start.add_argument("--rate-ml-per-hour", type=int, required=True)
    start.add_argument("--ordered-by", type=int, required=True, help="veterinarian staff id")
    add_instant_argument(start, "--starts-at")
    add_instant_argument(start, "--ends-at")
    stop = fluid.add_parser("stop", help="stop or complete a fluid order")
    stop.add_argument("fluid_order_id", type=int)
    stop.add_argument("--stopped-by", type=int, required=True, help="staff id")
    add_instant_argument(stop, "--at")
    stop.add_argument("--completed", action="store_true", help="mark completed, not stopped")
    listing = fluid.add_parser("list", help="list an admission's fluid orders")
    listing.add_argument("--admission-id", type=int, required=True)
    add_status_argument(listing, FLUID_STATUSES)
    add_limit_argument(listing)

    summary = add_group(commands, "discharge-summary", "written discharge summaries")
    show = summary.add_parser("show", help="show an admission's discharge summary")
    show.add_argument("admission_id", type=int)


_SPECS: dict[tuple[str, str], Spec] = {
    ("ward-cage", "add"): (
        create_ward_cage,
        ("name", "kind", "capacity", "max_weight_grams", "branch", "active"),
        True,
    ),
    ("ward-cage", "list"): (list_ward_cages, ("branch", "kind", "active_only"), False),
    ("ward-cage", "census"): (ward_census, ("branch",), False),
    ("admission", "admit"): (
        admit_animal,
        (
            "animal_id",
            "cage_id",
            "attending_vet_id",
            "reason",
            "diagnosis",
            "contagious",
            "admitted_at",
            "estimated_discharge_on",
        ),
        True,
    ),
    ("admission", "list"): (list_admissions, ("animal_id", "status", "branch", "limit"), False),
    ("admission", "show"): (get_admission, ("admission_id",), False),
    ("admission", "status"): (change_admission_status, ("admission_id", "status"), True),
    ("admission", "discharge"): (
        discharge_admission,
        ("admission_id", "summary", "discharged_by", "medications", "follow_up_on", "at"),
        True,
    ),
    **status_specs(
        "admission",
        {"transfer": "transferred", "deceased": "deceased"},
        end_admission,
        ("admission_id", "reason", "at"),
    ),
    ("admission", "overdue"): (overdue_admissions, ("as_of", "branch", "limit"), False),
    ("observation", "record"): (
        record_observation,
        (
            "admission_id",
            "recorded_by",
            "recorded_at",
            "temperature_c",
            "heart_rate",
            "respiratory_rate",
            "pain_score",
            "appetite",
            "mentation",
            "notes",
        ),
        True,
    ),
    ("observation", "list"): (list_observations, ("admission_id", "limit"), False),
    ("observation", "trend"): (observation_trend, ("admission_id",), False),
    ("fluid-order", "start"): (
        start_fluid_order,
        ("admission_id", "fluid_type", "rate_ml_per_hour", "ordered_by", "starts_at", "ends_at"),
        True,
    ),
    ("fluid-order", "stop"): (
        stop_fluid_order,
        ("fluid_order_id", "stopped_by", "at", "completed"),
        True,
    ),
    ("fluid-order", "list"): (list_fluid_orders, ("admission_id", "status", "limit"), False),
    ("discharge-summary", "show"): (get_discharge_summary, ("admission_id",), False),
}

_RENAMES = {("admission", "status"): {"status": "new_status"}}

handle = table_handler(_SPECS, _RENAMES)
