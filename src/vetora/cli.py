"""Thin CLI: parse arguments, call the domain, format the answer.

Every handler follows the exit-status contract in ``vetora.errors``:
0 answered, 1 negative/partial answer, 2 unusable input or environment.
``--json`` switches any command to machine-readable output, including errors.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from vetora import (
    __version__,
    cli_billing,
    cli_boarding,
    cli_branches,
    cli_clinical,
    cli_communications,
    cli_controlled,
    cli_insurance,
    cli_interop,
    cli_inventory,
    cli_lab,
    cli_nutrition,
    cli_permissions,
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
)
from vetora.backup import restore_database
from vetora.errors import StorageError, ValidationError, VetoraError
from vetora.health import health_report
from vetora.observability import LOG_FORMATS, LOG_LEVELS, configure_logging
from vetora.permissions import authorize
from vetora.store import Store

DEFAULT_DB = "vetora.db"

# Exhaustive dispatch: every top-level command the parser can produce
# maps to exactly one handler module here (init/health/restore are
# handled in run() itself). A command added to the parser without a
# handler fails the exhaustiveness test, not a user at runtime.
HANDLERS = {
    "branch": cli_branches,
    "owner": cli_registry,
    "animal": cli_registry,
    "staff": cli_registry,
    "room": cli_registry,
    "appointment": cli_registry,
    "waitlist": cli_registry,
    "visit": cli_clinical,
    "diagnosis": cli_clinical,
    "treatment": cli_clinical,
    "vaccination": cli_clinical,
    "plan": cli_clinical,
    "price": cli_billing,
    "invoice": cli_billing,
    "kennel": cli_boarding,
    "boarding": cli_boarding,
    "service-area": cli_services,
    "package": cli_services,
    "package-purchase": cli_services,
    "service-booking": cli_services,
    "nutrition-plan": cli_nutrition,
    "weight": cli_nutrition,
    "tele-consult": cli_telemedicine,
    "referral": cli_referrals,
    "preference": cli_communications,
    "consent": cli_communications,
    "communication": cli_communications,
    "medicine": cli_inventory,
    "supplier": cli_procurement,
    "purchase-order": cli_procurement,
    "controlled": cli_controlled,
    "stock-count": cli_inventory,
    "lab": cli_lab,
    "actor": cli_permissions,
    "settings": cli_permissions,
    "export": cli_transfer,
    "snapshot": cli_transfer,
    "import": cli_transfer,
    "backup": cli_transfer,
    "quality": cli_quality,
    "report": cli_reporting,
    "audit": cli_reporting,
    "reminder": cli_reporting,
    "rota": cli_rota,
    "insurer": cli_insurance,
    "policy": cli_insurance,
    "claim": cli_insurance,
    "procedure": cli_surgery,
    "surgery": cli_surgery,
    "bundle": cli_interop,
    "hl7": cli_interop,
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vetora",
        description="Operations CLI for veterinary practice networks.",
    )
    parser.add_argument("--version", action="version", version=f"vetora {__version__}")
    parser.add_argument(
        "--db",
        default=os.environ.get("VETORA_DB", DEFAULT_DB),
        help=f"database path (default {DEFAULT_DB}, or $VETORA_DB)",
    )
    parser.add_argument("--json", action="store_true", help="emit JSON instead of text")
    parser.add_argument(
        "--actor",
        default=os.environ.get("VETORA_ACTOR", ""),
        help="who is making the change (audited; or $VETORA_ACTOR)",
    )
    parser.add_argument(
        "--log-level",
        choices=LOG_LEVELS,
        default=os.environ.get("VETORA_LOG_LEVEL", "WARNING").upper(),
        help="log verbosity (or $VETORA_LOG_LEVEL)",
    )
    parser.add_argument(
        "--log-format",
        choices=LOG_FORMATS,
        default=os.environ.get("VETORA_LOG_FORMAT", "text").lower(),
        help="text or structured JSON logs on stderr (or $VETORA_LOG_FORMAT)",
    )
    parser.add_argument(
        "--log-file",
        default=os.environ.get("VETORA_LOG_FILE"),
        help="write logs to this file instead of stderr (or $VETORA_LOG_FILE)",
    )
    parser.set_defaults(action=None)
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("init", help="create or migrate the database")
    commands.add_parser("health", help="check database integrity, schema and counts")

    cli_branches.add_commands(commands)
    cli_registry.add_commands(commands)
    cli_clinical.add_commands(commands)
    cli_billing.add_commands(commands)
    cli_boarding.add_commands(commands)
    cli_services.add_commands(commands)
    cli_nutrition.add_commands(commands)
    cli_telemedicine.add_commands(commands)
    cli_referrals.add_commands(commands)
    cli_communications.add_commands(commands)
    cli_inventory.add_commands(commands)
    cli_procurement.add_commands(commands)
    cli_controlled.add_commands(commands)
    cli_insurance.add_commands(commands)
    cli_lab.add_commands(commands)
    cli_permissions.add_commands(commands)
    cli_transfer.add_commands(commands)
    cli_quality.add_commands(commands)
    cli_reporting.add_commands(commands)
    cli_rota.add_commands(commands)
    cli_surgery.add_commands(commands)
    cli_interop.add_commands(commands)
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


def _line(item: dict[str, Any]) -> str:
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
        raise StorageError(f"database {args.db} does not exist; run 'vetora init' first")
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
    except VetoraError as error:
        print(f"error [{error.code}]: {error.message}", file=sys.stderr)
        return error.exit_status
    try:
        payload = run(args)
    except VetoraError as error:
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
