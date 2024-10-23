"""CLI surface for pay rates and timesheets; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_branches import add_branch_option
from vetora.cli_dispatch import Spec, add_group, dispatch_table
from vetora.payroll import (
    ENTRY_KINDS,
    PERIOD_STATUSES,
    create_timesheet,
    get_timesheet,
    list_pay_rates,
    list_timesheets,
    set_pay_rate,
)
from vetora.payroll_entries import (
    add_timesheet_entry,
    generate_timesheet_entries,
    remove_timesheet_entry,
)
from vetora.payroll_lifecycle import approve_timesheet, lock_timesheet, submit_timesheet
from vetora.payroll_report import export_timesheet, timesheet_report
from vetora.store import Store


def _period_id(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("period_id", type=int)


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    rate = add_group(commands, "pay-rate", "effective-dated staff pay rates")
    setting = rate.add_parser("set", help="state or correct an hourly rate")
    setting.add_argument("--staff-id", type=int, required=True)
    setting.add_argument("--hourly", required=True, help="decimal, e.g. 25.50")
    setting.add_argument("--effective-from", required=True, help="YYYY-MM-DD")
    listing = rate.add_parser("list", help="list pay rates")
    listing.add_argument("--staff-id", type=int)
    listing.add_argument("--limit", type=int, default=500)

    sheet = add_group(commands, "timesheet", "staff hours from rotas, approved and exported")
    create = sheet.add_parser("create", help="open a pay period for one branch")
    create.add_argument("--starts-on", required=True, help="YYYY-MM-DD")
    create.add_argument("--ends-on", required=True, help="YYYY-MM-DD")
    add_branch_option(create)
    periods = sheet.add_parser("list", help="list pay periods, newest first")
    add_branch_option(periods, only=True)
    periods.add_argument("--status", choices=PERIOD_STATUSES)
    periods.add_argument("--limit", type=int, default=200)
    for verb, help_text in (
        ("show", "show one period with its entries"),
        ("generate", "reconcile entries with the published rota"),
        ("submit", "submit an open period for approval"),
        ("approve", "approve a submitted period (not its creator/submitter)"),
        ("lock", "lock an exported period"),
        ("report", "minutes, overtime flags and gross per person"),
    ):
        _period_id(sheet.add_parser(verb, help=help_text))
    entry = sheet.add_parser("entry-add", help="add a manual entry to an open period")
    _period_id(entry)
    entry.add_argument("--staff-id", type=int, required=True)
    entry.add_argument("--work-date", required=True, help="YYYY-MM-DD, inside the period")
    entry.add_argument("--minutes", type=int, required=True)
    entry.add_argument("--kind", choices=ENTRY_KINDS, default="regular")
    entry.add_argument("--note")
    removal = sheet.add_parser("entry-remove", help="remove an entry from an open period")
    _period_id(removal)
    removal.add_argument("entry_id", type=int)
    export = sheet.add_parser("export", help="write the payroll CSV for an approved period")
    _period_id(export)
    export.add_argument("--out", dest="out_path", required=True, help="CSV path (written 0600)")


_SPECS: dict[tuple[str, str], Spec] = {
    ("pay-rate", "set"): (set_pay_rate, ("staff_id", "hourly", "effective_from"), True),
    ("pay-rate", "list"): (list_pay_rates, ("staff_id", "limit"), False),
    ("timesheet", "create"): (create_timesheet, ("starts_on", "ends_on", "branch"), True),
    ("timesheet", "list"): (list_timesheets, ("branch", "status", "limit"), False),
    ("timesheet", "show"): (get_timesheet, ("period_id",), False),
    ("timesheet", "generate"): (generate_timesheet_entries, ("period_id",), True),
    ("timesheet", "entry-add"): (
        add_timesheet_entry,
        ("period_id", "staff_id", "work_date", "minutes", "kind", "note"),
        True,
    ),
    ("timesheet", "entry-remove"): (remove_timesheet_entry, ("period_id", "entry_id"), True),
    ("timesheet", "submit"): (submit_timesheet, ("period_id",), True),
    ("timesheet", "approve"): (approve_timesheet, ("period_id",), True),
    ("timesheet", "export"): (export_timesheet, ("period_id", "out_path"), True),
    ("timesheet", "lock"): (lock_timesheet, ("period_id",), True),
    ("timesheet", "report"): (timesheet_report, ("period_id",), False),
}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    return dispatch_table(store, args, _SPECS)
