"""CLI surface for preventive wellness; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_dispatch import (
    Spec,
    add_animal_argument,
    add_as_of_argument,
    add_date_argument,
    add_group,
    add_limit_argument,
    add_status_argument,
    dispatch_table,
    status_specs,
)
from vetora.errors import ValidationError
from vetora.store import Store
from vetora.wellness import (
    ITEM_KINDS,
    LIFE_STAGES,
    add_protocol_item,
    create_protocol,
    list_protocol_items,
    list_protocols,
    protocol_detail,
    set_protocol_active,
)
from vetora.wellness_checks import OVERALL_STATUSES, check_detail, list_checks, record_check
from vetora.wellness_enrolments import (
    ENROLMENT_STATUSES,
    change_enrolment_status,
    enrol_animal,
    get_enrolment,
    list_enrolments,
    overdue_enrolments,
)
from vetora.wellness_parasite import (
    PARASITE_KINDS,
    list_treatments,
    record_treatment,
    treatments_due,
)
from vetora.wellness_reporting import compliance_report


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    protocol = add_group(commands, "screening-protocol", "wellness screening protocols")
    add = protocol.add_parser("add", help="create a screening protocol")
    add.add_argument("--code", required=True)
    add.add_argument("--name", required=True)
    add.add_argument("--species", required=True, help="species, or 'any'")
    add.add_argument("--life-stage", choices=LIFE_STAGES, required=True)
    add.add_argument("--interval-days", type=int, required=True)
    listing = protocol.add_parser("list", help="list screening protocols")
    listing.add_argument("--species")
    listing.add_argument("--life-stage", choices=LIFE_STAGES)
    listing.add_argument("--active-only", action="store_true")
    add_limit_argument(listing)
    show = protocol.add_parser("show", help="show one protocol with its checklist")
    show.add_argument("protocol_id", type=int)
    for verb in ("deactivate", "activate"):
        step = protocol.add_parser(verb, help=f"{verb} a screening protocol")
        step.add_argument("protocol_id", type=int)
    item = protocol.add_parser("item-add", help="add a checklist item to a protocol")
    item.add_argument("--protocol-id", type=int, required=True)
    item.add_argument("--kind", choices=ITEM_KINDS, required=True)
    item.add_argument("--label", required=True)
    item.add_argument("--optional", action="store_false", dest="required")
    items = protocol.add_parser("item-list", help="list a protocol's checklist items")
    items.add_argument("--protocol-id", type=int, required=True)

    enrolment = add_group(commands, "wellness-enrolment", "animals on screening protocols")
    add = enrolment.add_parser("add", help="enrol an animal on a protocol")
    add_animal_argument(add, required=True)
    add.add_argument("--protocol-id", type=int, required=True)
    add.add_argument("--enrolled-by", type=int, required=True, help="staff id")
    add_date_argument(add, "--enrolled-on")
    add_date_argument(add, "--next-due-on")
    listing = enrolment.add_parser("list", help="list wellness enrolments, due date first")
    add_animal_argument(listing)
    add_status_argument(listing, ENROLMENT_STATUSES)
    add_limit_argument(listing)
    show = enrolment.add_parser("show", help="show one wellness enrolment")
    show.add_argument("enrolment_id", type=int)
    for verb in ("pause", "resume", "complete", "cancel"):
        step = enrolment.add_parser(verb, help=f"{verb} a wellness enrolment")
        step.add_argument("enrolment_id", type=int)
    overdue = enrolment.add_parser("overdue", help="active enrolments whose check is due")
    add_as_of_argument(overdue)
    add_limit_argument(overdue)
    compliance = enrolment.add_parser(
        "compliance", help="up-to-date percent per branch and species"
    )
    add_as_of_argument(compliance)
    compliance.add_argument("--branch", help="branch code or id")
    compliance.add_argument("--species")

    check = add_group(commands, "wellness-check", "wellness visits against a checklist")
    record = check.add_parser("record", help="record a wellness check and its items")
    record.add_argument("--enrolment-id", type=int, required=True)
    record.add_argument("--checked-by", type=int, required=True, help="veterinarian staff id")
    record.add_argument("--overall-status", choices=OVERALL_STATUSES, required=True)
    add_date_argument(record, "--checked-on")
    record.add_argument("--notes")
    record.add_argument(
        "--item",
        action="append",
        default=[],
        metavar="ID:STATUS[:FINDING]",
        help="checklist result, repeatable; status done, skipped or abnormal",
    )
    listing = check.add_parser("list", help="list an enrolment's checks, newest first")
    listing.add_argument("--enrolment-id", type=int, required=True)
    add_limit_argument(listing)
    show = check.add_parser("show", help="show one check with its item results")
    show.add_argument("check_id", type=int)

    parasite = add_group(commands, "parasite-treatment", "parasite prevention cover")
    record = parasite.add_parser("record", help="record a parasite treatment")
    add_animal_argument(record, required=True)
    record.add_argument("--product", required=True)
    record.add_argument("--kind", choices=PARASITE_KINDS, required=True)
    record.add_argument("--administered-by", type=int, required=True, help="staff id")
    add_date_argument(record, "--administered-on")
    record.add_argument("--interval-days", type=int, help="override the kind's default")
    record.add_argument("--batch")
    listing = parasite.add_parser("list", help="list an animal's parasite treatments")
    add_animal_argument(listing, required=True)
    listing.add_argument("--kind", choices=PARASITE_KINDS)
    add_limit_argument(listing)
    due = parasite.add_parser("due", help="latest cover per animal and kind now due")
    add_as_of_argument(due)
    add_limit_argument(due)


def _record_check(store: Store, *, actor: str, item: list[str], **kwargs: Any) -> Any:
    """Parse ``ID:STATUS[:FINDING]`` items; the domain judges coverage."""
    items = []
    for raw in item:
        parts = raw.split(":", 2)
        if len(parts) < 2 or not parts[0].isdigit():
            raise ValidationError(f"--item must be ID:STATUS[:FINDING], got {raw!r}")
        items.append(
            {
                "protocol_item_id": int(parts[0]),
                "status": parts[1],
                "finding": parts[2] if len(parts) == 3 else None,
            }
        )
    return record_check(store, actor=actor, items=items, **kwargs)


_SPECS: dict[tuple[str, str], Spec] = {
    ("screening-protocol", "add"): (
        create_protocol,
        ("code", "name", "species", "life_stage", "interval_days"),
        True,
    ),
    ("screening-protocol", "list"): (
        list_protocols,
        ("species", "life_stage", "active_only", "limit"),
        False,
    ),
    ("screening-protocol", "show"): (protocol_detail, ("protocol_id",), False),
    ("screening-protocol", "deactivate"): (
        set_protocol_active,
        ("protocol_id",),
        True,
        {"active": False},
    ),
    ("screening-protocol", "activate"): (
        set_protocol_active,
        ("protocol_id",),
        True,
        {"active": True},
    ),
    ("screening-protocol", "item-add"): (
        add_protocol_item,
        ("protocol_id", "kind", "label", "required"),
        True,
    ),
    ("screening-protocol", "item-list"): (list_protocol_items, ("protocol_id",), False),
    ("wellness-enrolment", "add"): (
        enrol_animal,
        ("animal_id", "protocol_id", "enrolled_by", "enrolled_on", "next_due_on"),
        True,
    ),
    ("wellness-enrolment", "list"): (
        list_enrolments,
        ("animal_id", "status", "limit"),
        False,
    ),
    ("wellness-enrolment", "show"): (get_enrolment, ("enrolment_id",), False),
    **status_specs(
        "wellness-enrolment",
        {
            "pause": "paused",
            "resume": "active",
            "complete": "completed",
            "cancel": "cancelled",
        },
        change_enrolment_status,
        ("enrolment_id",),
    ),
    ("wellness-enrolment", "overdue"): (overdue_enrolments, ("as_of", "limit"), False),
    ("wellness-enrolment", "compliance"): (
        compliance_report,
        ("as_of", "branch", "species"),
        False,
    ),
    ("wellness-check", "record"): (
        _record_check,
        ("enrolment_id", "checked_by", "overall_status", "checked_on", "notes", "item"),
        True,
    ),
    ("wellness-check", "list"): (list_checks, ("enrolment_id", "limit"), False),
    ("wellness-check", "show"): (check_detail, ("check_id",), False),
    ("parasite-treatment", "record"): (
        record_treatment,
        (
            "animal_id",
            "product",
            "kind",
            "administered_by",
            "administered_on",
            "interval_days",
            "batch",
        ),
        True,
    ),
    ("parasite-treatment", "list"): (list_treatments, ("animal_id", "kind", "limit"), False),
    ("parasite-treatment", "due"): (treatments_due, ("as_of", "limit"), False),
}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    return dispatch_table(store, args, _SPECS)
