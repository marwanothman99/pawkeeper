"""CLI surface for data-quality checks; parsing and formatting only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_branches import add_branch_option
from vetora.cli_dispatch import Spec, dispatch_spec
from vetora.quality import list_checks, run_quality
from vetora.quality_repairs import repair_quality
from vetora.quality_types import DEFAULT_CLAIM_AGEING_DAYS, SEVERITIES
from vetora.store import Store


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    quality = commands.add_parser(
        "quality", help="data-quality checks and safe repairs"
    ).add_subparsers(dest="action", required=True)
    check = quality.add_parser("check", help="run data-quality checks")
    check.add_argument("--as-of", help="judge staleness at this ISO-8601 instant")
    check.add_argument(
        "--check",
        dest="checks",
        action="append",
        metavar="CODE",
        help="run only this check (repeatable)",
    )
    check.add_argument(
        "--severity",
        dest="severities",
        action="append",
        choices=SEVERITIES,
        help="run only checks of this severity (repeatable)",
    )
    add_branch_option(check, only=True)
    check.add_argument(
        "--claim-ageing-days",
        type=int,
        default=DEFAULT_CLAIM_AGEING_DAYS,
        help="submitted-claim ageing threshold in days",
    )
    quality.add_parser("list-checks", help="list the check catalogue")
    repair = quality.add_parser("repair", help="dry-run or apply a safe repair for one check")
    repair.add_argument("--check", required=True, metavar="CODE")
    repair.add_argument(
        "--apply",
        action="store_true",
        help="apply the repair (default is a dry-run listing)",
    )
    repair.add_argument("--as-of", help="judge staleness at this ISO-8601 instant")
    add_branch_option(repair, only=True)


def _list_checks(store: Store) -> list[dict[str, Any]]:
    return list_checks()


# Dispatch table, as in cli_registry. Repair is a mutation needing
# the audited actor even for a dry-run, so strict mode can keep the
# whole repair surface manager-only.
_SPECS: dict[tuple[str, str], Spec] = {
    ("quality", "check"): (
        run_quality,
        ("as_of", "checks", "severities", "branch", "claim_ageing_days"),
        False,
    ),
    ("quality", "list-checks"): (_list_checks, (), False),
    ("quality", "repair"): (repair_quality, ("check", "apply", "as_of", "branch"), True),
}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    spec = _SPECS.get((args.command, args.action))
    if spec is None:
        return None
    return dispatch_spec(store, args, spec)
