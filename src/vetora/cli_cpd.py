"""CLI surface for staff registration and CPD; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_branches import add_branch_option
from vetora.cli_dispatch import (
    Spec,
    add_as_of_argument,
    add_date_argument,
    add_group,
    add_limit_argument,
    add_status_argument,
    table_handler,
)
from vetora.cpd import (
    CPD_CATEGORIES,
    cpd_category_summary,
    cpd_shortfall,
    cpd_summary,
    get_cpd_record,
    list_cpd_records,
    list_cpd_requirements,
    record_cpd,
    set_cpd_requirement,
)
from vetora.registry import STAFF_ROLES
from vetora.staff_registration import (
    REGISTRATION_STATUSES,
    change_registration_status,
    create_registration,
    get_registration,
    list_registrations,
    renew_registration,
)
from vetora.staff_registration_reporting import (
    registration_branch_summary,
    registration_expiring,
    registration_renewal_overdue,
)


def _staff_id(parser: argparse.ArgumentParser, *, required: bool = False) -> None:
    parser.add_argument("--staff-id", type=int, required=required)


def _year(parser: argparse.ArgumentParser, *, required: bool = False) -> None:
    parser.add_argument("--year", type=int, required=required, help="calendar year")


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    registration = add_group(commands, "registration", "staff professional registration")
    add = registration.add_parser("add", help="record a registration with a professional body")
    _staff_id(add, required=True)
    add.add_argument("--body", required=True, help="professional body, e.g. a veterinary council")
    add.add_argument("--number", dest="registration_number", required=True)
    add_date_argument(add, "--registered-on", required=True)
    add_date_argument(add, "--renews-on", required=True)
    add_status_argument(add, REGISTRATION_STATUSES, default="active")
    add.add_argument("--status-reason")
    listing = registration.add_parser("list", help="list registrations, soonest renewal first")
    _staff_id(listing)
    add_status_argument(listing, REGISTRATION_STATUSES)
    listing.add_argument("--body")
    add_branch_option(listing, only=True)
    add_limit_argument(listing)
    show = registration.add_parser("show", help="show one registration")
    show.add_argument("registration_id", type=int)
    status = registration.add_parser("status", help="record a status change by the body")
    status.add_argument("registration_id", type=int)
    status.add_argument("--status", dest="new_status", choices=REGISTRATION_STATUSES, required=True)
    status.add_argument("--status-reason")
    renew = registration.add_parser("renew", help="renew standing to a new renewal date")
    renew.add_argument("registration_id", type=int)
    add_date_argument(renew, "--renews-on", required=True)
    overdue = registration.add_parser("overdue", help="registrations past their renewal date")
    add_as_of_argument(overdue)
    add_branch_option(overdue, only=True)
    add_limit_argument(overdue)
    expiring = registration.add_parser("expiring", help="registrations renewing within a window")
    expiring.add_argument("--within-days", type=int, default=90)
    add_as_of_argument(expiring)
    add_branch_option(expiring, only=True)
    add_limit_argument(expiring)
    summary = registration.add_parser("branch-summary", help="standing counts per branch")
    add_as_of_argument(summary)

    cpd = add_group(commands, "cpd", "continuing professional development")
    record = cpd.add_parser("record", help="record a completed CPD activity")
    _staff_id(record, required=True)
    record.add_argument("--title", required=True)
    record.add_argument("--provider", required=True)
    add_date_argument(record, "--completed-on", required=True)
    record.add_argument("--hours", required=True, help="decimal hours, one place, e.g. 7.5")
    record.add_argument("--category", choices=CPD_CATEGORIES, required=True)
    record.add_argument("--evidence-reference")
    records = cpd.add_parser("list", help="list CPD records, newest first")
    _staff_id(records)
    records.add_argument("--category", choices=CPD_CATEGORIES)
    _year(records)
    add_branch_option(records, only=True)
    add_limit_argument(records)
    show_record = cpd.add_parser("show", help="show one CPD record")
    show_record.add_argument("record_id", type=int)
    requirement = cpd.add_parser("requirement-set", help="set the target hours for a role/year")
    requirement.add_argument("--role", choices=STAFF_ROLES, required=True)
    _year(requirement, required=True)
    requirement.add_argument("--target-hours", required=True, help="decimal hours, e.g. 35")
    requirements = cpd.add_parser("requirement-list", help="list role/year CPD targets")
    _year(requirements)
    requirements.add_argument("--role", choices=STAFF_ROLES)
    add_limit_argument(requirements)
    for verb, help_text in (
        ("summary", "each active staff member's year against their target"),
        ("shortfall", "staff below their target, worst shortfall first"),
        ("category-summary", "records, people and hours per category"),
    ):
        report = cpd.add_parser(verb, help=help_text)
        _year(report)
        add_branch_option(report, only=True)


_SPECS: dict[tuple[str, str], Spec] = {
    ("registration", "add"): (
        create_registration,
        (
            "staff_id",
            "body",
            "registration_number",
            "registered_on",
            "renews_on",
            "status",
            "status_reason",
        ),
        True,
    ),
    ("registration", "list"): (
        list_registrations,
        ("staff_id", "status", "body", "branch", "limit"),
        False,
    ),
    ("registration", "show"): (get_registration, ("registration_id",), False),
    ("registration", "status"): (
        change_registration_status,
        ("registration_id", "new_status", "status_reason"),
        True,
    ),
    ("registration", "renew"): (renew_registration, ("registration_id", "renews_on"), True),
    ("registration", "overdue"): (
        registration_renewal_overdue,
        ("as_of", "branch", "limit"),
        False,
    ),
    ("registration", "expiring"): (
        registration_expiring,
        ("within_days", "as_of", "branch", "limit"),
        False,
    ),
    ("registration", "branch-summary"): (registration_branch_summary, ("as_of",), False),
    ("cpd", "record"): (
        record_cpd,
        (
            "staff_id",
            "title",
            "provider",
            "completed_on",
            "hours",
            "category",
            "evidence_reference",
        ),
        True,
    ),
    ("cpd", "list"): (list_cpd_records, ("staff_id", "category", "year", "branch", "limit"), False),
    ("cpd", "show"): (get_cpd_record, ("record_id",), False),
    ("cpd", "requirement-set"): (set_cpd_requirement, ("role", "year", "target_hours"), True),
    ("cpd", "requirement-list"): (list_cpd_requirements, ("year", "role", "limit"), False),
    ("cpd", "summary"): (cpd_summary, ("year", "branch"), False),
    ("cpd", "shortfall"): (cpd_shortfall, ("year", "branch"), False),
    ("cpd", "category-summary"): (cpd_category_summary, ("year", "branch"), False),
}


handle = table_handler(_SPECS)
