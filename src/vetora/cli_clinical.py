"""CLI surface for clinical records; parsing and formatting only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.care_plans import (
    PLAN_KINDS,
    PLAN_STATUSES,
    care_plan_history,
    care_plans_due,
    change_care_plan_status,
    complete_care_plan,
    create_care_plan,
    list_care_plans,
)
from vetora.clinical import (
    DIAGNOSIS_STATUSES,
    SEVERITIES,
    TREATMENT_KINDS,
    add_diagnosis,
    add_treatment,
    close_visit,
    list_visits,
    open_visit,
    set_diagnosis_status,
    set_treatment_status,
    visit_record,
)
from vetora.store import Store
from vetora.vaccinations import record_vaccination, vaccinations_due


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    visit = commands.add_parser("visit", help="clinical visits").add_subparsers(
        dest="action", required=True
    )
    opening = visit.add_parser("open", help="open a visit")
    opening.add_argument("--animal-id", type=int, required=True)
    opening.add_argument("--veterinarian-id", type=int, required=True)
    opening.add_argument("--appointment-id", type=int)
    opening.add_argument("--started-at", required=True, help="ISO-8601 with timezone")
    opening.add_argument("--complaint", required=True)
    opening.add_argument("--notes")
    opening.add_argument("--weight-grams", type=int)
    listing = visit.add_parser("list", help="list visits")
    listing.add_argument("--animal-id", type=int)
    listing.add_argument("--status", choices=("open", "closed"))
    listing.add_argument("--limit", type=int, default=100)
    show = visit.add_parser("show", help="show a visit with diagnoses and treatments")
    show.add_argument("visit_id", type=int)
    closing = visit.add_parser("close", help="close a visit")
    closing.add_argument("visit_id", type=int)
    closing.add_argument("--ended-at", required=True, help="ISO-8601 with timezone")
    closing.add_argument("--notes")

    diagnosis = commands.add_parser("diagnosis", help="visit diagnoses").add_subparsers(
        dest="action", required=True
    )
    add = diagnosis.add_parser("add", help="add a diagnosis to an open visit")
    add.add_argument("--visit-id", type=int, required=True)
    add.add_argument("--code", required=True)
    add.add_argument("--description", required=True)
    add.add_argument("--severity", choices=SEVERITIES, default="moderate")
    status = diagnosis.add_parser("status", help="set a diagnosis status")
    status.add_argument("diagnosis_id", type=int)
    status.add_argument("--status", choices=DIAGNOSIS_STATUSES, required=True)

    treatment = commands.add_parser("treatment", help="visit treatments").add_subparsers(
        dest="action", required=True
    )
    add = treatment.add_parser("add", help="plan a treatment on an open visit")
    add.add_argument("--visit-id", type=int, required=True)
    add.add_argument("--kind", choices=TREATMENT_KINDS, required=True)
    add.add_argument("--description", required=True)
    add.add_argument("--quantity", type=int, default=1)
    add.add_argument("--price-code")
    done = treatment.add_parser("done", help="mark a treatment done")
    done.add_argument("treatment_id", type=int)
    done.add_argument("--performed-by", type=int, required=True)
    done.add_argument("--performed-at", help="ISO-8601 with timezone")
    cancel = treatment.add_parser("cancel", help="cancel a planned treatment")
    cancel.add_argument("treatment_id", type=int)

    vaccination = commands.add_parser("vaccination", help="vaccinations").add_subparsers(
        dest="action", required=True
    )
    record = vaccination.add_parser("record", help="record a vaccination")
    record.add_argument("--animal-id", type=int, required=True)
    record.add_argument("--vaccine", required=True)
    record.add_argument("--administered-on", required=True, help="YYYY-MM-DD")
    record.add_argument("--interval-days", type=int, required=True)
    record.add_argument("--administered-by", type=int, required=True)
    record.add_argument("--batch")
    record.add_argument("--visit-id", type=int)
    due = vaccination.add_parser("due", help="list boosters due on or before a date")
    due.add_argument("--on-or-before", required=True, help="YYYY-MM-DD")
    due.add_argument("--limit", type=int, default=200)

    plan = commands.add_parser("plan", help="recurring care plans").add_subparsers(
        dest="action", required=True
    )
    add = plan.add_parser("add", help="start a recurring care plan")
    add.add_argument("--animal-id", type=int, required=True)
    add.add_argument("--kind", choices=PLAN_KINDS, required=True)
    add.add_argument("--name", required=True)
    add.add_argument("--interval-days", type=int, required=True)
    add.add_argument("--starts-on", required=True, help="YYYY-MM-DD")
    add.add_argument("--ends-on", help="YYYY-MM-DD")
    add.add_argument("--price-code")
    add.add_argument("--notes")
    listing = plan.add_parser("list", help="list care plans")
    listing.add_argument("--animal-id", type=int)
    listing.add_argument("--status", choices=PLAN_STATUSES)
    listing.add_argument("--limit", type=int, default=200)
    due = plan.add_parser("due", help="active plans due on or before a date")
    due.add_argument("--on-or-before", required=True, help="YYYY-MM-DD")
    due.add_argument("--limit", type=int, default=200)
    complete = plan.add_parser("complete", help="record one occurrence")
    complete.add_argument("plan_id", type=int)
    complete.add_argument("--completed-on", required=True, help="YYYY-MM-DD")
    complete.add_argument("--visit-id", type=int)
    complete.add_argument("--administered-by", type=int, help="vaccination plans only")
    complete.add_argument("--batch")
    complete.add_argument("--notes")
    for verb, target in (("pause", "paused"), ("resume", "active"), ("cancel", "cancelled")):
        step = plan.add_parser(verb, help=f"mark a care plan {target}")
        step.add_argument("plan_id", type=int)
        step.set_defaults(target_status=target)
    history = plan.add_parser("history", help="occurrence history for a plan")
    history.add_argument("plan_id", type=int)


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    if args.command == "visit" and args.action == "open":
        return open_visit(
            store,
            actor=args.actor,
            animal_id=args.animal_id,
            veterinarian_id=args.veterinarian_id,
            started_at=args.started_at,
            presenting_complaint=args.complaint,
            appointment_id=args.appointment_id,
            notes=args.notes,
            weight_grams=args.weight_grams,
        )
    if args.command == "visit" and args.action == "list":
        return list_visits(store, animal_id=args.animal_id, status=args.status, limit=args.limit)
    if args.command == "visit" and args.action == "show":
        return visit_record(store, args.visit_id)
    if args.command == "visit" and args.action == "close":
        return close_visit(
            store,
            actor=args.actor,
            visit_id=args.visit_id,
            ended_at=args.ended_at,
            notes=args.notes,
        )
    if args.command == "diagnosis" and args.action == "add":
        return add_diagnosis(
            store,
            actor=args.actor,
            visit_id=args.visit_id,
            code=args.code,
            description=args.description,
            severity=args.severity,
        )
    if args.command == "diagnosis":
        return set_diagnosis_status(
            store, actor=args.actor, diagnosis_id=args.diagnosis_id, status=args.status
        )
    if args.command == "treatment" and args.action == "add":
        return add_treatment(
            store,
            actor=args.actor,
            visit_id=args.visit_id,
            kind=args.kind,
            description=args.description,
            quantity=args.quantity,
            price_code=args.price_code,
        )
    if args.command == "treatment" and args.action == "done":
        return set_treatment_status(
            store,
            actor=args.actor,
            treatment_id=args.treatment_id,
            status="done",
            performed_by=args.performed_by,
            performed_at=args.performed_at,
        )
    if args.command == "treatment":
        return set_treatment_status(
            store, actor=args.actor, treatment_id=args.treatment_id, status="cancelled"
        )
    if args.command == "vaccination" and args.action == "record":
        return record_vaccination(
            store,
            actor=args.actor,
            animal_id=args.animal_id,
            vaccine=args.vaccine,
            administered_on=args.administered_on,
            interval_days=args.interval_days,
            administered_by=args.administered_by,
            batch=args.batch,
            visit_id=args.visit_id,
        )
    if args.command == "vaccination":
        return vaccinations_due(store, on_or_before=args.on_or_before, limit=args.limit)
    if args.command == "plan" and args.action == "add":
        return create_care_plan(
            store,
            actor=args.actor,
            animal_id=args.animal_id,
            kind=args.kind,
            name=args.name,
            interval_days=args.interval_days,
            starts_on=args.starts_on,
            ends_on=args.ends_on,
            price_code=args.price_code,
            notes=args.notes,
        )
    if args.command == "plan" and args.action == "list":
        return list_care_plans(
            store, animal_id=args.animal_id, status=args.status, limit=args.limit
        )
    if args.command == "plan" and args.action == "due":
        return care_plans_due(store, on_or_before=args.on_or_before, limit=args.limit)
    if args.command == "plan" and args.action == "complete":
        return complete_care_plan(
            store,
            actor=args.actor,
            plan_id=args.plan_id,
            completed_on=args.completed_on,
            visit_id=args.visit_id,
            administered_by=args.administered_by,
            batch=args.batch,
            notes=args.notes,
        )
    if args.command == "plan" and args.action == "history":
        return care_plan_history(store, plan_id=args.plan_id)
    if args.command == "plan":
        return change_care_plan_status(
            store, actor=args.actor, plan_id=args.plan_id, new_status=args.target_status
        )
    return None
