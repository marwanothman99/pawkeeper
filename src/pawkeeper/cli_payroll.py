"""CLI surface for pay rates and timesheets; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from pawkeeper.cli_branches import add_branch_option
from pawkeeper.cli_dispatch import (
    Spec,
    add_date_argument,
    add_group,
    add_id_argument,
    add_limit_argument,
    add_status_argument,
    spec_table,
    table_handler,
)
from pawkeeper.payroll import (
    ENTRY_KINDS,
    PERIOD_STATUSES,
    create_timesheet,
    get_timesheet,
    list_pay_rates,
    list_timesheets,
    set_pay_rate,
)
from pawkeeper.payroll_entries import (
    add_timesheet_entry,
    generate_timesheet_entries,
    remove_timesheet_entry,
)
from pawkeeper.payroll_lifecycle import approve_timesheet, lock_timesheet, submit_timesheet
from pawkeeper.payroll_report import export_timesheet, timesheet_report


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    rate = add_group(commands, "pay-rate", "effective-dated staff pay rates")
    setting = rate.add_parser("set", help="state or correct an hourly rate")
    setting.add_argument("--staff-id", type=int, required=True)
    setting.add_argument("--hourly", required=True, help="decimal, e.g. 25.50")
    add_date_argument(setting, "--effective-from", required=True)
    listing = rate.add_parser("list", help="list pay rates")
    listing.add_argument("--staff-id", type=int)
    add_limit_argument(listing, default=500)

    sheet = add_group(commands, "timesheet", "staff hours from rotas, approved and exported")
    create = sheet.add_parser("create", help="open a pay period for one branch")
    add_date_argument(create, "--starts-on", required=True)
    add_date_argument(create, "--ends-on", required=True)
    add_branch_option(create)
    periods = sheet.add_parser("list", help="list pay periods, newest first")
    add_branch_option(periods, only=True)
    add_status_argument(periods, PERIOD_STATUSES)
    add_limit_argument(periods)
    for verb, help_text in (
        ("show", "show one period with its entries"),
        ("generate", "reconcile entries with the published rota"),
        ("submit", "submit an open period for approval"),
        ("approve", "approve a submitted period (not its creator/submitter)"),
        ("lock", "lock an exported period"),
        ("report", "minutes, overtime flags and gross per person"),
    ):
        add_id_argument(sheet.add_parser(verb, help=help_text), "period_id")
    entry = sheet.add_parser("entry-add", help="add a manual entry to an open period")
    add_id_argument(entry, "period_id")
    entry.add_argument("--staff-id", type=int, required=True)
    entry.add_argument("--work-date", required=True, help="YYYY-MM-DD, inside the period")
    entry.add_argument("--minutes", type=int, required=True)
    entry.add_argument("--kind", choices=ENTRY_KINDS, default="regular")
    entry.add_argument("--note")
    removal = sheet.add_parser("entry-remove", help="remove an entry from an open period")
    add_id_argument(removal, "period_id")
    removal.add_argument("entry_id", type=int)
    export = sheet.add_parser("export", help="write the payroll CSV for an approved period")
    add_id_argument(export, "period_id")
    export.add_argument("--out", dest="out_path", required=True, help="CSV path (written 0600)")


_SPECS: dict[tuple[str, str], Spec] = spec_table(
    "pay-rate",
    (
        ("set", set_pay_rate, "staff_id hourly effective_from", True),
        ("list", list_pay_rates, "staff_id limit", False),
    ),
) | spec_table(
    "timesheet",
    (
        ("create", create_timesheet, "starts_on ends_on branch", True),
        ("list", list_timesheets, "branch status limit", False),
        ("show", get_timesheet, "period_id", False),
        ("generate", generate_timesheet_entries, "period_id", True),
        ("entry-add", add_timesheet_entry, "period_id staff_id work_date minutes kind note", True),
        ("entry-remove", remove_timesheet_entry, "period_id entry_id", True),
        ("submit", submit_timesheet, "period_id", True),
        ("approve", approve_timesheet, "period_id", True),
        ("export", export_timesheet, "period_id out_path", True),
        ("lock", lock_timesheet, "period_id", True),
        ("report", timesheet_report, "period_id", False),
    ),
)


handle = table_handler(_SPECS)
