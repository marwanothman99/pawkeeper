"""CLI report leaves for equipment maintenance; parsing only.

The due, warranty and summary leaves of the ``equipment`` group,
split from ``cli_equipment`` so neither module outgrows the
command-surface shape the other areas keep.
"""

from __future__ import annotations

import argparse
from typing import Any

from pawkeeper.cli_dispatch import (
    Spec,
    add_as_of_argument,
    add_branch_argument,
    add_limit_argument,
    add_period_arguments,
    spec_table,
)
from pawkeeper.equipment import ASSET_CATEGORIES, TASK_TYPES
from pawkeeper.equipment_reporting import (
    calibration_due,
    due_maintenance,
    overdue_maintenance,
    warranty_expiring,
)
from pawkeeper.equipment_summaries import (
    asset_branch_summary,
    asset_category_summary,
    fault_branch_summary,
    fault_category_summary,
    maintenance_cost_branch_summary,
    maintenance_cost_category_summary,
)
from pawkeeper.equipment_temperature import temperature_summary


def add_report_commands(equipment: argparse._SubParsersAction[Any]) -> None:
    temp_summary = equipment.add_parser("temp-summary", help="cold-chain summary per asset")
    add_branch_argument(temp_summary)

    overdue = equipment.add_parser("overdue", help="overdue maintenance schedules")
    add_branch_argument(overdue)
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
        add_branch_argument(parser)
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


REPORT_SPECS: dict[tuple[str, str], Spec] = spec_table(
    "equipment",
    (
        ("temp-summary", temperature_summary, ("branch",), False),
        (
            "overdue",
            overdue_maintenance,
            ("branch", "task_type", "category", "as_of", "limit"),
            False,
        ),
        ("due", due_maintenance, ("branch", "task_type", "within_days", "as_of", "limit"), False),
        ("calibration-due", calibration_due, ("branch", "within_days", "as_of", "limit"), False),
        (
            "warranty-expiring",
            warranty_expiring,
            ("branch", "within_days", "as_of", "limit"),
            False,
        ),
        ("asset-summary", asset_branch_summary, ("as_of",), False),
        ("category-summary", asset_category_summary, ("as_of",), False),
        ("fault-summary", fault_branch_summary, ("from_date", "to_date", "as_of"), False),
        (
            "fault-category-summary",
            fault_category_summary,
            ("from_date", "to_date", "as_of"),
            False,
        ),
        ("cost-summary", maintenance_cost_branch_summary, ("from_date", "to_date"), False),
        (
            "cost-category-summary",
            maintenance_cost_category_summary,
            ("from_date", "to_date"),
            False,
        ),
    ),
)
