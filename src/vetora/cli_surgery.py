"""CLI surface for surgery procedures, cases and anaesthesia; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora import anaesthesia, surgery, surgery_lifecycle, surgery_observations
from vetora.cli_dispatch import Spec, dispatch_table
from vetora.clinical import SEVERITIES
from vetora.store import Store
from vetora.surgery_procedures import (
    create_procedure,
    deactivate_procedure,
    list_procedures,
)


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    procedure = commands.add_parser("procedure", help="surgery procedure catalogue")
    actions = procedure.add_subparsers(dest="action", required=True)
    add = actions.add_parser("add", help="add a procedure")
    add.add_argument("--code", required=True)
    add.add_argument("--name", required=True)
    add.add_argument("--typical-duration-minutes", type=int, required=True)
    add.add_argument("--price-code", help="price list code charged for this procedure")
    listing = actions.add_parser("list", help="list procedures")
    listing.add_argument("--active-only", action="store_true")
    deactivate = actions.add_parser("deactivate", help="deactivate a procedure")
    deactivate.add_argument("code")

    case = commands.add_parser("surgery", help="surgery cases and anaesthesia")
    actions = case.add_subparsers(dest="action", required=True)
    schedule = actions.add_parser("schedule", help="schedule a surgery case")
    schedule.add_argument("--animal-id", type=int, required=True)
    schedule.add_argument("--procedure-code", required=True)
    schedule.add_argument("--surgeon-id", type=int, required=True)
    schedule.add_argument("--anaesthetist-id", type=int, required=True)
    schedule.add_argument("--theatre-room-id", type=int, required=True)
    schedule.add_argument("--starts-at", required=True, help="ISO-8601 with timezone")
    schedule.add_argument("--duration-minutes", type=int, help="default: procedure typical")
    listing = actions.add_parser("list", help="list surgery cases")
    listing.add_argument("--status", choices=surgery.CASE_STATUSES)
    listing.add_argument("--animal-id", type=int)
    listing.add_argument("--surgeon-id", type=int)
    listing.add_argument("--date", help="YYYY-MM-DD")
    listing.add_argument("--branch", help="branch code")
    listing.add_argument("--limit", type=int, default=200)
    show = actions.add_parser("show", help="show a case with its anaesthesia record")
    show.add_argument("case_id", type=int)
    checklist = actions.add_parser("checklist", help="record pre-op checklist items")
    checklist.add_argument("case_id", type=int)
    checklist.add_argument("--fasting-confirmed", action=argparse.BooleanOptionalAction)
    checklist.add_argument("--consent-signed", action=argparse.BooleanOptionalAction)
    checklist.add_argument("--bloodwork-done", action=argparse.BooleanOptionalAction)
    checklist.add_argument("--weight-grams", type=int)
    for verb, help_text in (
        ("admit", "admit the animal"),
        ("anaesthetise", "start anaesthesia (checklist must be complete)"),
        ("start", "start the procedure"),
        ("recovery", "move to recovery"),
    ):
        step = actions.add_parser(verb, help=help_text)
        step.add_argument("case_id", type=int)
        step.add_argument("--at", help="ISO-8601 with timezone")
        step.set_defaults(reason=None)
    for verb in ("cancel", "postpone"):
        step = actions.add_parser(verb, help=f"{verb} a case with a reason")
        step.add_argument("case_id", type=int)
        step.add_argument("--reason", required=True)
        step.set_defaults(at=None)
    reschedule = actions.add_parser("reschedule", help="move a scheduled/postponed case")
    reschedule.add_argument("case_id", type=int)
    reschedule.add_argument("--starts-at", required=True, help="ISO-8601 with timezone")
    reschedule.add_argument("--duration-minutes", type=int)
    discharge = actions.add_parser("discharge", help="discharge from recovery")
    discharge.add_argument("case_id", type=int)
    discharge.add_argument("--instructions", required=True, help="post-op instructions")
    discharge.add_argument("--outcome", choices=surgery_lifecycle.OUTCOMES, default="recovered")
    discharge.add_argument("--at", help="ISO-8601 with timezone")
    discharge.add_argument("--follow-up-at", help="ISO-8601 with timezone")
    discharge.add_argument("--follow-up-room-id", type=int)
    discharge.add_argument("--follow-up-duration-minutes", type=int, default=30)
    plan = actions.add_parser("plan-drug", help="plan an anaesthesia protocol drug")
    plan.add_argument("case_id", type=int)
    plan.add_argument("--sku", required=True)
    plan.add_argument("--dose-mg-per-kg", required=True, help="exact decimal")
    plan.add_argument("--concentration-mg-per-ml", help="exact decimal")
    plan.add_argument("--quantity-units", type=int, default=1)
    plan.add_argument("--price-code")
    administer = actions.add_parser(
        "administer-drug", help="administer a planned drug, dispensing stock"
    )
    administer.add_argument("drug_id", type=int)
    administer.add_argument("--witness", help="required for controlled medicines")
    administer.add_argument("--administered-at", help="ISO-8601 with timezone")
    administer.add_argument("--dose-mg-per-kg", help="actual rate, exact decimal")
    administer.add_argument("--quantity-units", type=int)
    cancel_drug = actions.add_parser("cancel-drug", help="cancel a planned drug")
    cancel_drug.add_argument("drug_id", type=int)
    vitals = actions.add_parser("vitals", help="record a vitals observation")
    vitals.add_argument("case_id", type=int)
    vitals.add_argument("--recorded-at", required=True, help="ISO-8601 with timezone")
    vitals.add_argument("--heart-rate-bpm", type=int)
    vitals.add_argument("--respiratory-rate", type=int)
    vitals.add_argument("--spo2-percent", type=int)
    vitals.add_argument("--temperature-c", help="exact decimal, one place")
    vitals.add_argument("--systolic-bp", type=int)
    vitals.add_argument("--diastolic-bp", type=int)
    trend = actions.add_parser("vitals-trend", help="min/max/latest vitals summary")
    trend.add_argument("case_id", type=int)
    complication = actions.add_parser("complication", help="log a complication")
    complication.add_argument("case_id", type=int)
    complication.add_argument("--description", required=True)
    complication.add_argument("--severity", choices=SEVERITIES, default="moderate")
    complication.add_argument("--recorded-at", help="ISO-8601 with timezone")
    resolve = actions.add_parser("complication-resolve", help="mark a complication resolved")
    resolve.add_argument("complication_id", type=int)
    resolve.add_argument("--resolved-at", help="ISO-8601 with timezone")


# Dispatch table: (command, action) -> domain function, the argument
# names it takes (argparse dests match domain parameters), and whether
# it is a mutation needing the audited actor. Advance verbs share
# ``advance_case`` with their target status as a constant.
_SPECS: dict[tuple[str, str], Spec] = {
    ("procedure", "add"): (
        create_procedure,
        ("code", "name", "typical_duration_minutes", "price_code"),
        True,
    ),
    ("procedure", "list"): (list_procedures, ("active_only",), False),
    ("procedure", "deactivate"): (deactivate_procedure, ("code",), True),
    ("surgery", "schedule"): (
        surgery.schedule_case,
        (
            "animal_id",
            "procedure_code",
            "surgeon_id",
            "anaesthetist_id",
            "theatre_room_id",
            "starts_at",
            "duration_minutes",
        ),
        True,
    ),
    ("surgery", "list"): (
        surgery.list_cases,
        ("status", "animal_id", "surgeon_id", "date", "branch", "limit"),
        False,
    ),
    ("surgery", "show"): (surgery_observations.surgery_record, ("case_id",), False),
    ("surgery", "checklist"): (
        surgery.update_checklist,
        ("case_id", "fasting_confirmed", "consent_signed", "bloodwork_done", "weight_grams"),
        True,
    ),
    ("surgery", "admit"): (
        surgery_lifecycle.advance_case,
        ("case_id", "at", "reason"),
        True,
        {"new_status": "admitted"},
    ),
    ("surgery", "anaesthetise"): (
        surgery_lifecycle.advance_case,
        ("case_id", "at", "reason"),
        True,
        {"new_status": "anaesthetised"},
    ),
    ("surgery", "start"): (
        surgery_lifecycle.advance_case,
        ("case_id", "at", "reason"),
        True,
        {"new_status": "in_progress"},
    ),
    ("surgery", "recovery"): (
        surgery_lifecycle.advance_case,
        ("case_id", "at", "reason"),
        True,
        {"new_status": "recovery"},
    ),
    ("surgery", "cancel"): (
        surgery_lifecycle.advance_case,
        ("case_id", "at", "reason"),
        True,
        {"new_status": "cancelled"},
    ),
    ("surgery", "postpone"): (
        surgery_lifecycle.advance_case,
        ("case_id", "at", "reason"),
        True,
        {"new_status": "postponed"},
    ),
    ("surgery", "reschedule"): (
        surgery_lifecycle.reschedule_case,
        ("case_id", "starts_at", "duration_minutes"),
        True,
    ),
    ("surgery", "discharge"): (
        surgery_lifecycle.discharge_case,
        (
            "case_id",
            "instructions",
            "outcome",
            "at",
            "follow_up_at",
            "follow_up_room_id",
            "follow_up_duration_minutes",
        ),
        True,
    ),
    ("surgery", "plan-drug"): (
        anaesthesia.plan_drug,
        (
            "case_id",
            "sku",
            "dose_mg_per_kg",
            "concentration_mg_per_ml",
            "quantity_units",
            "price_code",
        ),
        True,
    ),
    ("surgery", "administer-drug"): (
        anaesthesia.administer_drug,
        ("drug_id", "witness", "administered_at", "dose_mg_per_kg", "quantity_units"),
        True,
    ),
    ("surgery", "cancel-drug"): (anaesthesia.cancel_drug, ("drug_id",), True),
    ("surgery", "vitals"): (
        surgery_observations.record_vitals,
        (
            "case_id",
            "recorded_at",
            "heart_rate_bpm",
            "respiratory_rate",
            "spo2_percent",
            "temperature_c",
            "systolic_bp",
            "diastolic_bp",
        ),
        True,
    ),
    ("surgery", "vitals-trend"): (surgery_observations.vitals_trend, ("case_id",), False),
    ("surgery", "complication"): (
        surgery_observations.add_complication,
        ("case_id", "description", "severity", "recorded_at"),
        True,
    ),
    ("surgery", "complication-resolve"): (
        surgery_observations.resolve_complication,
        ("complication_id", "resolved_at"),
        True,
    ),
}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    return dispatch_table(store, args, _SPECS, extra_renames={"date": "on_date"})
