"""CLI surface for clinical records; parsing and formatting only."""

from __future__ import annotations

import argparse
from typing import Any

from pawkeeper.care_plans import (
    PLAN_KINDS,
    PLAN_STATUSES,
    care_plan_history,
    care_plans_due,
    change_care_plan_status,
    complete_care_plan,
    create_care_plan,
    list_care_plans,
)
from pawkeeper.cli_dispatch import (
    Spec,
    add_animal_argument,
    add_date_argument,
    add_instant_argument,
    add_limit_argument,
    add_status_argument,
    add_status_verbs,
    spec_table,
    table_handler,
)
from pawkeeper.clinical import (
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
from pawkeeper.vaccinations import record_vaccination, vaccinations_due


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    visit = commands.add_parser("visit", help="clinical visits").add_subparsers(
        dest="action", required=True
    )
    opening = visit.add_parser("open", help="open a visit")
    add_animal_argument(opening, required=True)
    opening.add_argument("--veterinarian-id", type=int, required=True)
    opening.add_argument("--appointment-id", type=int)
    add_instant_argument(opening, "--started-at", required=True)
    opening.add_argument("--complaint", required=True)
    opening.add_argument("--notes")
    opening.add_argument("--weight-grams", type=int)
    listing = visit.add_parser("list", help="list visits")
    add_animal_argument(listing)
    add_status_argument(listing, ("open", "closed"))
    add_limit_argument(listing, default=100)
    show = visit.add_parser("show", help="show a visit with diagnoses and treatments")
    show.add_argument("visit_id", type=int)
    closing = visit.add_parser("close", help="close a visit")
    closing.add_argument("visit_id", type=int)
    add_instant_argument(closing, "--ended-at", required=True)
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
    add_status_argument(status, DIAGNOSIS_STATUSES, required=True)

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
    add_instant_argument(done, "--performed-at")
    cancel = treatment.add_parser("cancel", help="cancel a planned treatment")
    cancel.add_argument("treatment_id", type=int)
    cancel.set_defaults(performed_by=None, performed_at=None)

    vaccination = commands.add_parser("vaccination", help="vaccinations").add_subparsers(
        dest="action", required=True
    )
    record = vaccination.add_parser("record", help="record a vaccination")
    add_animal_argument(record, required=True)
    record.add_argument("--vaccine", required=True)
    add_date_argument(record, "--administered-on", required=True)
    record.add_argument("--interval-days", type=int, required=True)
    record.add_argument("--administered-by", type=int, required=True)
    record.add_argument("--batch")
    record.add_argument("--visit-id", type=int)
    due = vaccination.add_parser("due", help="list boosters due on or before a date")
    add_date_argument(due, "--on-or-before", required=True)
    add_limit_argument(due)

    plan = commands.add_parser("plan", help="recurring care plans").add_subparsers(
        dest="action", required=True
    )
    add = plan.add_parser("add", help="start a recurring care plan")
    add_animal_argument(add, required=True)
    add.add_argument("--kind", choices=PLAN_KINDS, required=True)
    add.add_argument("--name", required=True)
    add.add_argument("--interval-days", type=int, required=True)
    add_date_argument(add, "--starts-on", required=True)
    add_date_argument(add, "--ends-on")
    add.add_argument("--price-code")
    add.add_argument("--notes")
    listing = plan.add_parser("list", help="list care plans")
    add_animal_argument(listing)
    add_status_argument(listing, PLAN_STATUSES)
    add_limit_argument(listing)
    due = plan.add_parser("due", help="active plans due on or before a date")
    add_date_argument(due, "--on-or-before", required=True)
    add_limit_argument(due)
    complete = plan.add_parser("complete", help="record one occurrence")
    complete.add_argument("plan_id", type=int)
    add_date_argument(complete, "--completed-on", required=True)
    complete.add_argument("--visit-id", type=int)
    complete.add_argument("--administered-by", type=int, help="vaccination plans only")
    complete.add_argument("--batch")
    complete.add_argument("--notes")
    add_status_verbs(
        plan,
        {"pause": "paused", "resume": "active", "cancel": "cancelled"},
        id_dest="plan_id",
        noun="a care plan",
    )
    history = plan.add_parser("history", help="occurrence history for a plan")
    history.add_argument("plan_id", type=int)


_SPECS: dict[tuple[str, str], Spec] = (
    spec_table(
        "visit",
        (
            (
                "open",
                open_visit,
                "animal_id veterinarian_id started_at complaint appointment_id notes weight_grams",
                True,
            ),
            ("list", list_visits, "animal_id status limit", False),
            ("show", visit_record, "visit_id", False),
            ("close", close_visit, "visit_id ended_at notes", True),
        ),
    )
    | spec_table(
        "diagnosis",
        (
            ("add", add_diagnosis, "visit_id code description severity", True),
            ("status", set_diagnosis_status, "diagnosis_id status", True),
        ),
    )
    | spec_table(
        "treatment",
        (
            ("add", add_treatment, "visit_id kind description quantity price_code", True),
            (
                "done",
                set_treatment_status,
                "treatment_id performed_by performed_at",
                True,
                {"status": "done"},
            ),
            (
                "cancel",
                set_treatment_status,
                "treatment_id performed_by performed_at",
                True,
                {"status": "cancelled"},
            ),
        ),
    )
    | spec_table(
        "vaccination",
        (
            (
                "record",
                record_vaccination,
                "animal_id vaccine administered_on interval_days administered_by batch visit_id",
                True,
            ),
            ("due", vaccinations_due, "on_or_before limit", False),
        ),
    )
    | spec_table(
        "plan",
        (
            (
                "add",
                create_care_plan,
                "animal_id kind name interval_days starts_on ends_on price_code notes",
                True,
            ),
            ("list", list_care_plans, "animal_id status limit", False),
            ("due", care_plans_due, "on_or_before limit", False),
            (
                "complete",
                complete_care_plan,
                "plan_id completed_on visit_id administered_by batch notes",
                True,
            ),
            ("history", care_plan_history, "plan_id", False),
            ("pause", change_care_plan_status, "plan_id target_status", True),
            ("resume", change_care_plan_status, "plan_id target_status", True),
            ("cancel", change_care_plan_status, "plan_id target_status", True),
        ),
    )
)
_RENAMES = {
    ("visit", "open"): {"complaint": "presenting_complaint"},
    ("plan", "pause"): {"target_status": "new_status"},
    ("plan", "resume"): {"target_status": "new_status"},
    ("plan", "cancel"): {"target_status": "new_status"},
}


handle = table_handler(_SPECS, _RENAMES)
