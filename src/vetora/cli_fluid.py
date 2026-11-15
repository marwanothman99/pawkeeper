"""CLI surface for fluid plans and treatment sheets; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_dispatch import (
    Spec,
    add_group,
    add_instant_argument,
    add_limit_argument,
    add_status_argument,
    spec_table,
    table_handler,
)
from vetora.fluid_therapy import (
    PLAN_STATUSES,
    ROUTES,
    close_fluid_plan,
    fluid_balance,
    get_fluid_plan,
    list_fluid_administrations,
    list_fluid_plans,
    prescribe_fluid_plan,
    record_fluid_administration,
)
from vetora.hospital_fluids import FLUID_TYPES
from vetora.registry import STAFF_ROLES
from vetora.treatment_tasks import (
    TASK_STATUSES,
    TASK_TYPES,
    get_treatment_task,
    list_treatment_tasks,
    overdue_treatment_tasks,
    resolve_treatment_task,
    schedule_treatment_tasks,
    ward_workload,
)


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    plan = add_group(commands, "fluid-plan", "weight-based fluid therapy plans")
    prescribe = plan.add_parser("prescribe", help="prescribe a fluid plan (veterinarian)")
    prescribe.add_argument("--admission-id", type=int, required=True)
    prescribe.add_argument("--prescribed-by", type=int, required=True, help="veterinarian staff id")
    prescribe.add_argument("--fluid-type", choices=FLUID_TYPES, required=True)
    prescribe.add_argument(
        "--rate-ml-per-kg-hr-tenths", type=int, required=True, help="tenths of ml/kg/hr"
    )
    prescribe.add_argument("--weight-kg-tenths", type=int, required=True, help="tenths of a kg")
    prescribe.add_argument("--dehydration-percent", type=int, default=0)
    prescribe.add_argument("--maintenance-ml-per-day", type=int, default=0)
    prescribe.add_argument("--ongoing-losses-ml-per-day", type=int, default=0)
    add_instant_argument(prescribe, "--started-at")
    listing = plan.add_parser("list", help="list an admission's fluid plans")
    listing.add_argument("--admission-id", type=int, required=True)
    add_status_argument(listing, PLAN_STATUSES)
    add_limit_argument(listing)
    show = plan.add_parser("show", help="show one fluid plan with variance")
    show.add_argument("plan_id", type=int)
    administer = plan.add_parser("administer", help="chart a volume given against a plan")
    administer.add_argument("plan_id", type=int)
    administer.add_argument("--recorded-by", type=int, required=True, help="staff id")
    administer.add_argument("--volume-ml", type=int, required=True)
    administer.add_argument("--losses-ml", type=int, default=0)
    administer.add_argument("--route", choices=ROUTES, default="iv")
    add_instant_argument(administer, "--recorded-at")
    administer.add_argument("--notes")
    charted = plan.add_parser("administrations", help="list a plan's charted volumes")
    charted.add_argument("plan_id", type=int)
    add_limit_argument(charted)
    for verb, help_text in (
        ("stop", "stop a fluid plan with a reason"),
        ("complete", "complete a fluid plan at its planned end"),
    ):
        step = plan.add_parser(verb, help=help_text)
        step.add_argument("plan_id", type=int)
        step.add_argument("--stopped-by", type=int, required=True, help="staff id")
        if verb == "stop":
            step.add_argument("--reason", required=True)
        add_instant_argument(step, "--at")
    balance = plan.add_parser("balance", help="an admission's fluid balance")
    balance.add_argument("--admission-id", type=int, required=True)

    task = add_group(commands, "treatment-task", "inpatient treatment sheets")
    schedule = task.add_parser("schedule", help="schedule a task or recurring series")
    schedule.add_argument("--admission-id", type=int, required=True)
    schedule.add_argument("--task-type", choices=TASK_TYPES, required=True)
    schedule.add_argument("--description", required=True)
    add_instant_argument(schedule, "--scheduled-at", required=True)
    schedule.add_argument("--assigned-role", choices=STAFF_ROLES, default="nurse")
    schedule.add_argument("--interval-hours", type=int)
    schedule.add_argument("--occurrences", type=int, default=1)
    listing = task.add_parser("list", help="list an admission's treatment sheet")
    listing.add_argument("--admission-id", type=int, required=True)
    add_status_argument(listing, TASK_STATUSES)
    listing.add_argument("--assigned-role", choices=STAFF_ROLES)
    add_limit_argument(listing)
    show = task.add_parser("show", help="show one treatment task")
    show.add_argument("task_id", type=int)
    for verb, help_text in (
        ("done", "complete a task in its window"),
        ("miss", "mark a task missed"),
        ("skip", "skip a task with a reason"),
    ):
        step = task.add_parser(verb, help=help_text)
        step.add_argument("task_id", type=int)
        if verb == "done":
            step.add_argument("--done-by", type=int, required=True, help="staff id")
        if verb == "skip":
            step.add_argument("--reason", required=True)
        add_instant_argument(step, "--at")
    overdue = task.add_parser("overdue", help="pending tasks past their schedule")
    add_instant_argument(overdue, "--as-of")
    overdue.add_argument("--assigned-role", choices=STAFF_ROLES)
    overdue.add_argument("--branch", help="branch code or id")
    add_limit_argument(overdue)
    workload = task.add_parser("workload", help="task counts per role, zeroes included")
    add_instant_argument(workload, "--as-of")
    workload.add_argument("--branch", help="branch code or id")


_SPECS: dict[tuple[str, str], Spec] = spec_table(
    "fluid-plan",
    (
        (
            "prescribe",
            prescribe_fluid_plan,
            (
                "admission_id prescribed_by fluid_type rate_ml_per_kg_hr_tenths",
                "weight_kg_tenths dehydration_percent maintenance_ml_per_day",
                "ongoing_losses_ml_per_day started_at",
            ),
            True,
        ),
        ("list", list_fluid_plans, "admission_id status limit", False),
        ("show", get_fluid_plan, "plan_id", False),
        (
            "administer",
            record_fluid_administration,
            "plan_id recorded_by volume_ml losses_ml route recorded_at notes",
            True,
        ),
        ("administrations", list_fluid_administrations, "plan_id limit", False),
        (
            "stop",
            close_fluid_plan,
            "plan_id stopped_by reason at",
            True,
            {"new_status": "stopped"},
        ),
        (
            "complete",
            close_fluid_plan,
            "plan_id stopped_by at",
            True,
            {"new_status": "completed"},
        ),
        ("balance", fluid_balance, "admission_id", False),
    ),
) | spec_table(
    "treatment-task",
    (
        (
            "schedule",
            schedule_treatment_tasks,
            (
                "admission_id task_type description scheduled_at",
                "assigned_role interval_hours occurrences",
            ),
            True,
        ),
        ("list", list_treatment_tasks, "admission_id status assigned_role limit", False),
        ("show", get_treatment_task, "task_id", False),
        (
            "done",
            resolve_treatment_task,
            "task_id done_by at",
            True,
            {"new_status": "done"},
        ),
        ("miss", resolve_treatment_task, "task_id at", True, {"new_status": "missed"}),
        (
            "skip",
            resolve_treatment_task,
            "task_id reason at",
            True,
            {"new_status": "skipped"},
        ),
        ("overdue", overdue_treatment_tasks, "as_of assigned_role branch limit", False),
        ("workload", ward_workload, "as_of branch", False),
    ),
)

handle = table_handler(_SPECS)
