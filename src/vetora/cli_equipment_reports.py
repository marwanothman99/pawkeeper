"""CLI report leaves for equipment maintenance; parsing only.

The due, warranty and summary leaves of the ``equipment`` group,
split from ``cli_equipment`` so neither module outgrows the
command-surface shape the other areas keep.
"""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_dispatch import (
    Spec,
    add_as_of_argument,
    add_limit_argument,
    add_period_arguments,
)
from vetora.equipment import ASSET_CATEGORIES, TASK_TYPES
from vetora.equipment_reporting import (
    calibration_due,
    due_maintenance,
    overdue_maintenance,
    warranty_expiring,
)
from vetora.equipment_summaries import (
    asset_branch_summary,
    asset_category_summary,
    fault_branch_summary,
    fault_category_summary,
    maintenance_cost_branch_summary,
    maintenance_cost_category_summary,
)
from vetora.equipment_temperature import temperature_summary


def add_report_commands(equipment: argparse._SubParsersAction[Any]) -> None:
    temp_summary = equipment.add_parser("temp-summary", help="cold-chain summary per asset")
    temp_summary.add_argument("--branch", help="branch code")

    overdue = equipment.add_parser("overdue", help="overdue maintenance schedules")
    overdue.add_argument("--branch", help="branch code")
    overdue.add_argument("--task-type", choices=TASK_TYPES)
    overdue.add_argument("--category", choices=ASSET_CATEGORIES)
    add_as_of_argument(overdue)
    add_limit_argument(overdue)

    for name, help_text, default_days in (
        ("due", "maintenance due within a window", 30),
        ("calibration-due", "imaging/lab calibration due within a window", 30),
        ("warranty-expiring", "warranties expiring within a window", 90),
    ):
        parser = equipment.add_parser(name, help=help_text)
        parser.add_argument("--branch", help="branch code")
        if name == "due":
            parser.add_argument("--task-type", choices=TASK_TYPES)
        parser.add_argument("--within-days", type=int, default=default_days)
        add_as_of_argument(parser)
        add_limit_argument(parser)

    for name, help_text in (
        ("asset-summary", "assets per branch"),
        ("category-summary", "assets per category"),
    ):
        add_as_of_argument(equipment.add_parser(name, help=help_text))
    for name, help_text in (
        ("fault-summary", "faults per branch"),
        ("fault-category-summary", "faults per category"),
    ):
        parser = equipment.add_parser(name, help=help_text)
        add_period_arguments(parser)
        add_as_of_argument(parser)
    for name, help_text in (
        ("cost-summary", "maintenance cost per branch"),
        ("cost-category-summary", "maintenance cost per category"),
    ):
        add_period_arguments(equipment.add_parser(name, help=help_text))


REPORT_SPECS: dict[tuple[str, str], Spec] = {
    ("equipment", "temp-summary"): (temperature_summary, ("branch",), False),
    ("equipment", "overdue"): (
        overdue_maintenance,
        ("branch", "task_type", "category", "as_of", "limit"),
        False,
    ),
    ("equipment", "due"): (
        due_maintenance,
        ("branch", "task_type", "within_days", "as_of", "limit"),
        False,
    ),
    ("equipment", "calibration-due"): (
        calibration_due,
        ("branch", "within_days", "as_of", "limit"),
        False,
    ),
    ("equipment", "warranty-expiring"): (
        warranty_expiring,
        ("branch", "within_days", "as_of", "limit"),
        False,
    ),
    ("equipment", "asset-summary"): (asset_branch_summary, ("as_of",), False),
    ("equipment", "category-summary"): (asset_category_summary, ("as_of",), False),
    ("equipment", "fault-summary"): (
        fault_branch_summary,
        ("from_date", "to_date", "as_of"),
        False,
    ),
    ("equipment", "fault-category-summary"): (
        fault_category_summary,
        ("from_date", "to_date", "as_of"),
        False,
    ),
    ("equipment", "cost-summary"): (
        maintenance_cost_branch_summary,
        ("from_date", "to_date"),
        False,
    ),
    ("equipment", "cost-category-summary"): (
        maintenance_cost_category_summary,
        ("from_date", "to_date"),
        False,
    ),
}
