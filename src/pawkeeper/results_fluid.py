"""Typed fluid-therapy and treatment-sheet result shapes.

Keys mirror the plan, administration and task SELECT lists plus
the derived figures presented beside them: a plan's deficit
(weight x dehydration), the volume its rate implies by now (or by
its stop), what was actually administered, and the variance
between them; a task's late flag and whole minutes overdue; one
admission's fluid balance and one role's ward workload. The
converters are the one place those derivations happen, so the CLI
and reports never restate the arithmetic.
"""

from __future__ import annotations

import sqlite3
from typing import TypedDict, cast

from pawkeeper.common import bool_fields, now_iso, row_converter
from pawkeeper.results import AnimalRefResult, AuditedResult, NotesResult
from pawkeeper.validation import parse_instant


class WardRefResult(AuditedResult, AnimalRefResult):
    """The admission, animal and branch every ward record names."""

    id: int
    admission_id: int
    branch_id: int
    branch_code: str
    status: str


class AllowanceResult(TypedDict):
    """Deficit and daily allowances a plan and its balance share."""

    deficit_ml: int
    maintenance_ml_per_day: int
    ongoing_losses_ml_per_day: int


class FluidPlan(WardRefResult, AllowanceResult):
    prescribed_by: int
    prescribed_by_name: str
    fluid_type: str
    rate_ml_per_kg_hr_tenths: int
    rate_ml_per_kg_hr: float
    weight_kg_tenths: int
    weight_kg: float
    dehydration_percent: int
    started_at: str
    stopped_by: int | None
    stopped_by_name: str | None
    stopped_at: str | None
    stop_reason: str | None
    administrations: int
    administered_ml: int
    losses_ml: int
    expected_ml: float
    variance_ml: float
    variance_percent: float | None


class FluidAdministration(AuditedResult, NotesResult):
    id: int
    plan_id: int
    admission_id: int
    animal_id: int
    recorded_by: int
    recorded_by_name: str
    recorded_at: str
    volume_ml: int
    losses_ml: int
    route: str


class TreatmentTask(WardRefResult):
    task_type: str
    description: str
    scheduled_at: str
    interval_hours: int | None
    assigned_role: str
    done_by: int | None
    done_by_name: str | None
    done_at: str | None
    skip_reason: str | None
    late: bool
    minutes_overdue: int


class FluidBalance(AllowanceResult):
    admission_id: int
    animal_id: int
    animal_name: str
    plans: int
    active_plans: int
    administrations: int
    administered_ml: int
    losses_ml: int
    net_ml: int


class WardWorkload(TypedDict):
    assigned_role: str
    pending: int
    overdue: int
    done: int
    missed: int
    skipped: int
    next_scheduled_at: str | None


def fluid_plan_from_row(row: sqlite3.Row) -> FluidPlan:
    """A plan with its deficit, expected volume and variance.

    Expected volume is the prescribed rate over the elapsed time
    to the stop (or to now while active); variance is administered
    minus expected, as a percentage of expected once any volume
    was due. The deficit is weight x dehydration percent x 10 ml,
    exact in the stored tenths.
    """
    plan = bool_fields(row)
    rate = int(plan["rate_ml_per_kg_hr_tenths"]) / 10
    weight = int(plan["weight_kg_tenths"]) / 10
    plan["rate_ml_per_kg_hr"] = rate
    plan["weight_kg"] = weight
    plan["deficit_ml"] = int(plan["weight_kg_tenths"]) * int(plan["dehydration_percent"])
    start = parse_instant(str(plan["started_at"]), field="started at")
    end_text = plan["stopped_at"] or now_iso()
    hours = max(0.0, (parse_instant(str(end_text), field="stopped at") - start).total_seconds())
    expected = round(rate * weight * hours / 3600, 1)
    plan["expected_ml"] = expected
    variance = round(int(plan["administered_ml"]) - expected, 1)
    plan["variance_ml"] = variance
    plan["variance_percent"] = round(variance * 100 / expected, 1) if expected else None
    return cast(FluidPlan, plan)


def treatment_task_from_row(row: sqlite3.Row) -> TreatmentTask:
    """A task with its late flag and minutes overdue derived.

    A done task is late when it was completed after its scheduled
    instant; a pending one is overdue by the whole minutes between
    its schedule and now. Other statuses carry neither.
    """
    task = bool_fields(row)
    scheduled = parse_instant(str(task["scheduled_at"]), field="scheduled at")
    done_at = task["done_at"]
    task["late"] = bool(done_at and parse_instant(str(done_at), field="done at") > scheduled)
    if task["status"] == "pending":
        elapsed = (parse_instant(now_iso(), field="now") - scheduled).total_seconds()
        task["minutes_overdue"] = max(0, int(elapsed // 60))
    else:
        task["minutes_overdue"] = 0
    return cast(TreatmentTask, task)


administration_from_row = row_converter(FluidAdministration)
balance_from_row = row_converter(FluidBalance)
workload_from_row = row_converter(WardWorkload)
