"""CLI surface for surgery procedures, cases and anaesthesia; parsing only."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from vetora import anaesthesia, surgery, surgery_lifecycle, surgery_observations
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


def _advance(status: str) -> Callable[[Store, argparse.Namespace], Any]:
    def handler(store: Store, args: argparse.Namespace) -> Any:
        return surgery_lifecycle.advance_case(
            store,
            actor=args.actor,
            case_id=args.case_id,
            new_status=status,
            at=args.at,
            reason=args.reason,
        )

    return handler


_HANDLERS: dict[tuple[str, str], Callable[[Store, argparse.Namespace], Any]] = {
    ("procedure", "add"): lambda store, args: create_procedure(
        store,
        actor=args.actor,
        code=args.code,
        name=args.name,
        typical_duration_minutes=args.typical_duration_minutes,
        price_code=args.price_code,
    ),
    ("procedure", "list"): lambda store, args: list_procedures(store, active_only=args.active_only),
    ("procedure", "deactivate"): lambda store, args: deactivate_procedure(
        store, actor=args.actor, code=args.code
    ),
    ("surgery", "schedule"): lambda store, args: surgery.schedule_case(
        store,
        actor=args.actor,
        animal_id=args.animal_id,
        procedure_code=args.procedure_code,
        surgeon_id=args.surgeon_id,
        anaesthetist_id=args.anaesthetist_id,
        theatre_room_id=args.theatre_room_id,
        starts_at=args.starts_at,
        duration_minutes=args.duration_minutes,
    ),
    ("surgery", "list"): lambda store, args: surgery.list_cases(
        store,
        status=args.status,
        animal_id=args.animal_id,
        surgeon_id=args.surgeon_id,
        on_date=args.date,
        branch=args.branch,
        limit=args.limit,
    ),
    ("surgery", "show"): lambda store, args: surgery_observations.surgery_record(
        store, args.case_id
    ),
    ("surgery", "checklist"): lambda store, args: surgery.update_checklist(
        store,
        actor=args.actor,
        case_id=args.case_id,
        fasting_confirmed=args.fasting_confirmed,
        consent_signed=args.consent_signed,
        bloodwork_done=args.bloodwork_done,
        weight_grams=args.weight_grams,
    ),
    ("surgery", "admit"): _advance("admitted"),
    ("surgery", "anaesthetise"): _advance("anaesthetised"),
    ("surgery", "start"): _advance("in_progress"),
    ("surgery", "recovery"): _advance("recovery"),
    ("surgery", "cancel"): _advance("cancelled"),
    ("surgery", "postpone"): _advance("postponed"),
    ("surgery", "reschedule"): lambda store, args: surgery_lifecycle.reschedule_case(
        store,
        actor=args.actor,
        case_id=args.case_id,
        starts_at=args.starts_at,
        duration_minutes=args.duration_minutes,
    ),
    ("surgery", "discharge"): lambda store, args: surgery_lifecycle.discharge_case(
        store,
        actor=args.actor,
        case_id=args.case_id,
        instructions=args.instructions,
        outcome=args.outcome,
        at=args.at,
        follow_up_at=args.follow_up_at,
        follow_up_room_id=args.follow_up_room_id,
        follow_up_duration_minutes=args.follow_up_duration_minutes,
    ),
    ("surgery", "plan-drug"): lambda store, args: anaesthesia.plan_drug(
        store,
        actor=args.actor,
        case_id=args.case_id,
        sku=args.sku,
        dose_mg_per_kg=args.dose_mg_per_kg,
        concentration_mg_per_ml=args.concentration_mg_per_ml,
        quantity_units=args.quantity_units,
        price_code=args.price_code,
    ),
    ("surgery", "administer-drug"): lambda store, args: anaesthesia.administer_drug(
        store,
        actor=args.actor,
        drug_id=args.drug_id,
        witness=args.witness,
        administered_at=args.administered_at,
        dose_mg_per_kg=args.dose_mg_per_kg,
        quantity_units=args.quantity_units,
    ),
    ("surgery", "cancel-drug"): lambda store, args: anaesthesia.cancel_drug(
        store, actor=args.actor, drug_id=args.drug_id
    ),
    ("surgery", "vitals"): lambda store, args: surgery_observations.record_vitals(
        store,
        actor=args.actor,
        case_id=args.case_id,
        recorded_at=args.recorded_at,
        heart_rate_bpm=args.heart_rate_bpm,
        respiratory_rate=args.respiratory_rate,
        spo2_percent=args.spo2_percent,
        temperature_c=args.temperature_c,
        systolic_bp=args.systolic_bp,
        diastolic_bp=args.diastolic_bp,
    ),
    ("surgery", "vitals-trend"): lambda store, args: surgery_observations.vitals_trend(
        store, args.case_id
    ),
    ("surgery", "complication"): lambda store, args: surgery_observations.add_complication(
        store,
        actor=args.actor,
        case_id=args.case_id,
        description=args.description,
        severity=args.severity,
        recorded_at=args.recorded_at,
    ),
    ("surgery", "complication-resolve"): lambda store, args: (
        surgery_observations.resolve_complication(
            store,
            actor=args.actor,
            complication_id=args.complication_id,
            resolved_at=args.resolved_at,
        )
    ),
}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    handler = _HANDLERS.get((args.command, args.action))
    return handler(store, args) if handler is not None else None
