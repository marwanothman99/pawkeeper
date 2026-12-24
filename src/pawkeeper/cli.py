"""Thin CLI: parse arguments, call the domain, format the answer.

Every handler follows the exit-status contract in ``pawkeeper.errors``:
0 answered, 1 negative/partial answer, 2 unusable input or environment.
``--json`` switches any command to machine-readable output, including errors.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pawkeeper import (
    __version__,
    cli_behaviour,
    cli_billing,
    cli_boarding,
    cli_branches,
    cli_breeding,
    cli_chronic,
    cli_clinical,
    cli_communications,
    cli_complaints,
    cli_controlled,
    cli_cpd,
    cli_credit,
    cli_dental,
    cli_end_of_life,
    cli_equipment,
    cli_estimates,
    cli_fluid,
    cli_health_plans,
    cli_home_visits,
    cli_hospital,
    cli_imaging,
    cli_incidents,
    cli_insurance,
    cli_interop,
    cli_inventory,
    cli_lab,
    cli_nutrition,
    cli_payroll,
    cli_permissions,
    cli_pharmacy,
    cli_procurement,
    cli_quality,
    cli_referrals,
    cli_registry,
    cli_reporting,
    cli_rota,
    cli_services,
    cli_surgery,
    cli_telemedicine,
    cli_transfer,
    cli_travel,
    cli_triage,
    cli_wellness,
)
from pawkeeper.backup import restore_database
from pawkeeper.errors import PawkeeperError, StorageError, ValidationError
from pawkeeper.health import health_report
from pawkeeper.observability import LOG_FORMATS, LOG_LEVELS, configure_logging
from pawkeeper.permissions import authorize
from pawkeeper.store import Store

DEFAULT_DB = "pawkeeper.db"

# Exhaustive dispatch: every top-level command the parser can produce
# maps to exactly one handler module here (init/health/restore are
# handled in run() itself). A command added to the parser without a
# handler fails the exhaustiveness test, not a user at runtime.
_HANDLER_MODULES = {
    cli_branches: ("branch",),
    cli_registry: ("owner", "animal", "staff", "room", "appointment", "waitlist"),
    cli_clinical: ("visit", "diagnosis", "treatment", "vaccination", "plan"),
    cli_billing: ("price", "invoice"),
    cli_credit: ("credit-account", "debt", "debt-chase", "payment-plan"),
    cli_estimates: ("estimate",),
    cli_equipment: ("equipment",),
    cli_boarding: ("kennel", "boarding"),
    cli_services: ("service-area", "package", "package-purchase", "service-booking"),
    cli_nutrition: ("nutrition-plan", "weight"),
    cli_dental: ("dental-chart", "tooth-finding", "dental-treatment"),
    cli_chronic: (
        "chronic-condition",
        "monitoring",
        "medication-schedule",
        "adherence",
        "flare",
    ),
    cli_wellness: (
        "screening-protocol",
        "wellness-enrolment",
        "wellness-check",
        "parasite-treatment",
    ),
    cli_hospital: ("ward-cage", "admission", "observation", "fluid-order", "discharge-summary"),
    cli_fluid: ("fluid-plan", "treatment-task"),
    cli_breeding: ("heat-cycle", "mating", "pregnancy-check", "litter", "neonate", "breeding"),
    cli_behaviour: (
        "behaviour-assessment",
        "training-plan",
        "training-session",
        "behaviour-incident",
    ),
    cli_telemedicine: ("tele-consult",),
    cli_home_visits: ("home-visit",),
    cli_end_of_life: ("euthanasia", "death", "body-care", "condolence"),
    cli_referrals: ("referral",),
    cli_communications: ("preference", "consent", "communication"),
    cli_inventory: ("medicine", "stock-count"),
    cli_pharmacy: ("pharmacy",),
    cli_procurement: ("supplier", "purchase-order"),
    cli_controlled: ("controlled",),
    cli_insurance: ("insurer", "policy", "claim"),
    cli_lab: ("lab",),
    cli_imaging: ("imaging",),
    cli_triage: ("triage", "critical-care"),
    cli_permissions: ("actor", "settings"),
    cli_transfer: ("export", "snapshot", "import", "backup"),
    cli_quality: ("quality",),
    cli_reporting: ("report", "audit", "reminder"),
    cli_rota: ("rota",),
    cli_payroll: ("pay-rate", "timesheet"),
    cli_cpd: ("registration", "cpd"),
    cli_health_plans: ("health-plan", "plan-enrolment", "plan-payment"),
    cli_complaints: ("complaint", "feedback"),
    cli_incidents: ("incident",),
    cli_travel: ("travel-rule", "travel-certificate"),
    cli_surgery: ("procedure", "surgery"),
    cli_interop: ("bundle", "hl7"),
}
HANDLERS = {
    command: module for module, commands in _HANDLER_MODULES.items() for command in commands
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pawkeeper",
        description="Operations CLI for veterinary practice networks.",
    )
    parser.add_argument("--version", action="version", version=f"pawkeeper {__version__}")
    parser.add_argument(
        "--db",
        default=os.environ.get("PAWKEEPER_DB", DEFAULT_DB),
        help=f"database path (default {DEFAULT_DB}, or $PAWKEEPER_DB)",
    )
    parser.add_argument("--json", action="store_true", help="emit JSON instead of text")
    parser.add_argument(
        "--actor",
        default=os.environ.get("PAWKEEPER_ACTOR", ""),
        help="who is making the change (audited; or $PAWKEEPER_ACTOR)",
    )
    parser.add_argument(
        "--log-level",
        choices=LOG_LEVELS,
        default=os.environ.get("PAWKEEPER_LOG_LEVEL", "WARNING").upper(),
        help="log verbosity (or $PAWKEEPER_LOG_LEVEL)",
    )
    parser.add_argument(
        "--log-format",
        choices=LOG_FORMATS,
        default=os.environ.get("PAWKEEPER_LOG_FORMAT", "text").lower(),
        help="text or structured JSON logs on stderr (or $PAWKEEPER_LOG_FORMAT)",
    )
    parser.add_argument(
        "--log-file",
        default=os.environ.get("PAWKEEPER_LOG_FILE"),
        help="write logs to this file instead of stderr (or $PAWKEEPER_LOG_FILE)",
    )
    parser.set_defaults(action=None)
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("init", help="create or migrate the database")
    commands.add_parser("health", help="check database integrity, schema and counts")

    for module in _HANDLER_MODULES:
        module.add_commands(commands)
    return parser


def _render(payload: Any, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
        return
    if isinstance(payload, list):
        if not payload:
            print("(none)")
            return
        for item in payload:
            print(_line(item))
        return
    if isinstance(payload, dict) and any(
        isinstance(value, dict | list) for value in payload.values()
    ):
        for key, value in payload.items():
            if isinstance(value, list):
                print(f"{key}:")
                for item in value:
                    print(f"  {_line(item) if isinstance(item, dict) else item}")
                if not value:
                    print("  (none)")
            elif isinstance(value, dict):
                print(f"{key}: {_line(value)}")
            elif value is not None:
                print(f"{key}={value}")
        return
    print(_line(payload))


def _line(item: Mapping[str, Any]) -> str:
    parts = [f"{key}={value}" for key, value in item.items() if value is not None]
    return "  ".join(parts)


def run(args: argparse.Namespace) -> Any:
    if args.command == "restore":
        # Restore replaces the file, so it must not open (and thereby
        # create) the database first - but when a database exists, its
        # strict-mode rules still govern who may replace it.
        if Path(args.db).exists():
            with Store(Path(args.db)) as existing:
                authorize(existing, actor=args.actor, command="restore", action=None)
        return restore_database(
            database_path=args.db, backup_path=args.backup_path, force=args.force
        )
    if args.command not in ("init", "health") and not Path(args.db).exists():
        # Opening a Store creates and migrates the file; a typo'd path
        # must not silently become a new empty clinic database.
        raise StorageError(f"database {args.db} does not exist; run 'pawkeeper init' first")
    with Store(Path(args.db)) as store:
        authorize(store, actor=args.actor, command=args.command, action=args.action)
        if args.command == "init":
            return {"database": args.db, "schema_version": store.schema_version}
        if args.command == "health":
            return health_report(store)
        module = HANDLERS.get(args.command)
        if module is None:
            raise ValidationError(f"unhandled command {args.command!r}")
        handled = module.handle(store, args)
        if handled is None:
            raise ValidationError(
                f"unhandled command {(args.command + ' ' + str(args.action)).strip()!r}"
            )
        return handled


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    started = time.monotonic()
    try:
        logger = configure_logging(
            level=args.log_level, log_format=args.log_format, log_file=args.log_file
        )
    except PawkeeperError as error:
        print(f"error [{error.code}]: {error.message}", file=sys.stderr)
        return error.exit_status
    try:
        payload = run(args)
    except PawkeeperError as error:
        logger.info(
            "command failed",
            extra={
                "command": args.command,
                "exit_status": error.exit_status,
                "duration_ms": round((time.monotonic() - started) * 1000),
                "error_code": error.code,
            },
        )
        if args.json:
            print(json.dumps(error.as_dict(), indent=2, sort_keys=True), file=sys.stderr)
        else:
            print(f"error [{error.code}]: {error.message}", file=sys.stderr)
        return error.exit_status
    exit_status = 0
    if args.command == "health" and isinstance(payload, dict) and payload.get("status") != "ok":
        exit_status = 1
    if (
        args.command == "quality"
        and args.action == "check"
        and isinstance(payload, dict)
        and int(payload.get("error_count", 0) or 0) > 0
    ):
        # Error-severity findings are a negative answer; warnings and
        # info alone still answer successfully (documented contract).
        exit_status = 1
    if (
        args.command == "travel-certificate"
        and args.action == "readiness"
        and isinstance(payload, dict)
        and not payload.get("ready", True)
    ):
        # Unmet destination requirements are a negative answer.
        exit_status = 1
    if isinstance(payload, dict) and int(payload.get("failed", 0) or 0) > 0:
        # A partial import is a negative/partial answer, never success.
        exit_status = 1
    logger.info(
        "command completed",
        extra={
            "command": args.command,
            "exit_status": exit_status,
            "duration_ms": round((time.monotonic() - started) * 1000),
        },
    )
    _render(payload, as_json=args.json)
    return exit_status


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
