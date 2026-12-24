"""CLI surface for equipment and facilities maintenance; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from pawkeeper.cli_dispatch import (
    Spec,
    add_branch_argument,
    add_date_argument,
    add_group,
    add_instant_argument,
    add_limit_argument,
    add_period_arguments,
    add_status_argument,
    spec_table,
    table_handler,
)
from pawkeeper.cli_equipment_reports import REPORT_SPECS, add_report_commands
from pawkeeper.equipment import (
    ASSET_CATEGORIES,
    ASSET_STATUSES,
    FAULT_SEVERITIES,
    FAULT_STATUSES,
    RECORD_RESULTS,
    TASK_TYPES,
    create_equipment_asset,
    list_equipment_assets,
    update_equipment_asset,
)
from pawkeeper.equipment_faults import (
    list_fault_reports,
    report_fault,
    resolve_fault,
    start_fault,
)
from pawkeeper.equipment_records import list_maintenance_records, record_maintenance
from pawkeeper.equipment_reporting import (
    equipment_detail,
)
from pawkeeper.equipment_schedules import (
    create_maintenance_schedule,
    deactivate_maintenance_schedule,
    list_maintenance_schedules,
)
from pawkeeper.equipment_status import (
    retire_equipment_asset,
    return_to_service,
    take_out_of_service,
)
from pawkeeper.equipment_temperature import (
    list_temperature_logs,
    record_temperature,
    temperature_excursions,
)


def _asset_verbs(group: argparse._SubParsersAction[Any], verbs: tuple[str, ...]) -> dict[str, Any]:
    parsers = {}
    for verb in verbs:
        step = group.add_parser(verb, help=f"{verb} an equipment asset")
        step.add_argument("asset_id", type=int)
        parsers[verb] = step
    return parsers


def _asset_filter(parser: argparse.ArgumentParser, *, required: bool = False) -> None:
    parser.add_argument("--asset-id", type=int, required=required)


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    equipment = add_group(commands, "equipment", "equipment and facilities maintenance")
    add = equipment.add_parser("add", help="register an equipment asset")
    add.add_argument("--name", required=True)
    add.add_argument("--category", choices=ASSET_CATEGORIES, required=True)
    add_date_argument(add, "--acquired-on", required=True)
    add_branch_argument(add)
    add.add_argument("--room-id", type=int)
    add.add_argument("--manufacturer")
    add.add_argument("--model")
    add.add_argument("--serial-number")
    add_date_argument(add, "--warranty-until")
    add.add_argument("--location")
    add.add_argument("--storage-min-c", help="cold-chain minimum, e.g. 2.0")
    add.add_argument("--storage-max-c", help="cold-chain maximum, e.g. 8.0")
    add.add_argument("--notes")

    listing = equipment.add_parser("list", help="list equipment assets")
    add_branch_argument(listing)
    listing.add_argument("--category", choices=ASSET_CATEGORIES)
    add_status_argument(listing, ASSET_STATUSES)
    listing.add_argument("--room-id", type=int)
    listing.add_argument("--search", help="name, serial, manufacturer or model text")
    add_limit_argument(listing)

    verbs = _asset_verbs(
        equipment, ("show", "update", "out-of-service", "return-to-service", "retire")
    )
    update = verbs["update"]
    update.add_argument("--name")
    update.add_argument("--manufacturer")
    update.add_argument("--model")
    update.add_argument("--serial-number")
    add_date_argument(update, "--warranty-until")
    update.add_argument("--clear-warranty", action="store_true")
    update.add_argument("--room-id", type=int)
    update.add_argument("--clear-room", action="store_true")
    update.add_argument("--location")
    update.add_argument("--storage-min-c")
    update.add_argument("--storage-max-c")
    update.add_argument("--clear-storage-range", action="store_true")
    update.add_argument("--notes")
    verbs["out-of-service"].add_argument("--reason", required=True)
    verbs["retire"].add_argument("--reason", required=True)
    add_instant_argument(verbs["retire"], "--retired-at")

    schedule_add = equipment.add_parser("schedule-add", help="schedule recurring maintenance")
    _asset_filter(schedule_add, required=True)
    schedule_add.add_argument("--task-type", choices=TASK_TYPES, required=True)
    schedule_add.add_argument("--interval-days", type=int, required=True)
    add_date_argument(schedule_add, "--first-due-on")
    add_date_argument(schedule_add, "--last-done-on")
    schedule_add.add_argument("--notes")

    schedule_list = equipment.add_parser("schedule-list", help="list maintenance schedules")
    _asset_filter(schedule_list)
    add_branch_argument(schedule_list)
    schedule_list.add_argument("--task-type", choices=TASK_TYPES)
    schedule_list.add_argument("--active-only", action="store_true")
    add_limit_argument(schedule_list)

    schedule_off = equipment.add_parser(
        "schedule-deactivate", help="deactivate a maintenance schedule"
    )
    schedule_off.add_argument("schedule_id", type=int)

    record_add = equipment.add_parser("record-add", help="record a maintenance act")
    record_add.add_argument("--asset-id", type=int, required=True)
    record_add.add_argument("--result", choices=RECORD_RESULTS, required=True)
    record_add.add_argument("--task-type", choices=TASK_TYPES)
    record_add.add_argument("--schedule-id", type=int)
    record_add.add_argument("--performed-by-staff-id", type=int)
    record_add.add_argument("--external-provider")
    add_instant_argument(record_add, "--performed-at")
    record_add.add_argument("--cost", default="0", help="cost amount, e.g. 120.00")
    record_add.add_argument("--certificate-reference")
    add_date_argument(record_add, "--next-due-override")
    record_add.add_argument("--notes")

    record_list = equipment.add_parser("record-list", help="list maintenance records")
    _asset_filter(record_list)
    add_branch_argument(record_list)
    record_list.add_argument("--task-type", choices=TASK_TYPES)
    record_list.add_argument("--result", choices=RECORD_RESULTS)
    record_list.add_argument("--schedule-id", type=int)
    add_period_arguments(record_list)
    add_limit_argument(record_list)

    fault_report = equipment.add_parser("fault-report", help="report an equipment fault")
    fault_report.add_argument("--asset-id", type=int, required=True)
    fault_report.add_argument("--reported-by-staff-id", type=int, required=True)
    fault_report.add_argument("--severity", choices=FAULT_SEVERITIES, required=True)
    fault_report.add_argument("--description", required=True)
    add_instant_argument(fault_report, "--reported-at")

    fault_list = equipment.add_parser("fault-list", help="list fault reports")
    _asset_filter(fault_list)
    add_branch_argument(fault_list)
    add_status_argument(fault_list, FAULT_STATUSES)
    fault_list.add_argument("--severity", choices=FAULT_SEVERITIES)
    add_limit_argument(fault_list)

    fault_start = equipment.add_parser("fault-start", help="start work on a fault")
    fault_start.add_argument("fault_id", type=int)
    fault_resolve = equipment.add_parser("fault-resolve", help="resolve a fault")
    fault_resolve.add_argument("fault_id", type=int)
    fault_resolve.add_argument("--resolved-by-staff-id", type=int, required=True)
    fault_resolve.add_argument("--resolution", required=True)
    add_instant_argument(fault_resolve, "--resolved-at")

    temp_log = equipment.add_parser("temp-log", help="log a cold-chain temperature")
    temp_log.add_argument("--asset-id", type=int, required=True)
    temp_log.add_argument("--recorded-by-staff-id", type=int, required=True)
    temp_log.add_argument("--temperature-c", required=True, help="e.g. 4.5 or -18.0")
    add_instant_argument(temp_log, "--recorded-at")
    temp_log.add_argument("--notes")

    for name, help_text in (
        ("temp-list", "list temperature logs"),
        ("excursions", "list out-of-range temperature logs"),
    ):
        parser = equipment.add_parser(name, help=help_text)
        _asset_filter(parser)
        add_branch_argument(parser)
        if name == "temp-list":
            parser.add_argument("--excursions-only", action="store_true")
        add_period_arguments(parser)
        add_limit_argument(parser)

    add_report_commands(equipment)


_MAIN_SPECS: dict[tuple[str, str], Spec] = spec_table(
    "equipment",
    (
        (
            "add",
            create_equipment_asset,
            (
                "name",
                "category",
                "acquired_on",
                "branch",
                "room_id",
                "manufacturer",
                "model",
                "serial_number",
                "warranty_until",
                "location",
                "storage_min_c",
                "storage_max_c",
                "notes",
            ),
            True,
        ),
        (
            "list",
            list_equipment_assets,
            ("branch", "category", "status", "room_id", "search", "limit"),
            False,
        ),
        ("show", equipment_detail, ("asset_id",), False),
        (
            "update",
            update_equipment_asset,
            (
                "asset_id",
                "name",
                "manufacturer",
                "model",
                "serial_number",
                "warranty_until",
                "clear_warranty",
                "room_id",
                "clear_room",
                "location",
                "storage_min_c",
                "storage_max_c",
                "clear_storage_range",
                "notes",
            ),
            True,
        ),
        ("out-of-service", take_out_of_service, ("asset_id", "reason"), True),
        ("return-to-service", return_to_service, ("asset_id",), True),
        ("retire", retire_equipment_asset, ("asset_id", "reason", "retired_at"), True),
        (
            "schedule-add",
            create_maintenance_schedule,
            ("asset_id", "task_type", "interval_days", "first_due_on", "last_done_on", "notes"),
            True,
        ),
        (
            "schedule-list",
            list_maintenance_schedules,
            ("asset_id", "branch", "task_type", "active_only", "limit"),
            False,
        ),
        ("schedule-deactivate", deactivate_maintenance_schedule, ("schedule_id",), True),
        (
            "record-add",
            record_maintenance,
            (
                "asset_id",
                "result",
                "task_type",
                "schedule_id",
                "performed_by_staff_id",
                "external_provider",
                "performed_at",
                "cost",
                "certificate_reference",
                "next_due_override",
                "notes",
            ),
            True,
        ),
        (
            "record-list",
            list_maintenance_records,
            (
                "asset_id",
                "branch",
                "task_type",
                "result",
                "schedule_id",
                "from_date",
                "to_date",
                "limit",
            ),
            False,
        ),
        (
            "fault-report",
            report_fault,
            ("asset_id", "reported_by_staff_id", "severity", "description", "reported_at"),
            True,
        ),
        (
            "fault-list",
            list_fault_reports,
            ("asset_id", "branch", "status", "severity", "limit"),
            False,
        ),
        ("fault-start", start_fault, ("fault_id",), True),
        (
            "fault-resolve",
            resolve_fault,
            ("fault_id", "resolved_by_staff_id", "resolution", "resolved_at"),
            True,
        ),
        (
            "temp-log",
            record_temperature,
            ("asset_id", "recorded_by_staff_id", "temperature_c", "recorded_at", "notes"),
            True,
        ),
        (
            "temp-list",
            list_temperature_logs,
            ("asset_id", "branch", "excursions_only", "from_date", "to_date", "limit"),
            False,
        ),
        (
            "excursions",
            temperature_excursions,
            ("asset_id", "branch", "from_date", "to_date", "limit"),
            False,
        ),
    ),
)
_SPECS: dict[tuple[str, str], Spec] = {**_MAIN_SPECS, **REPORT_SPECS}
handle = table_handler(_SPECS)
