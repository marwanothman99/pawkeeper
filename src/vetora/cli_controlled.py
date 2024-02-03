"""CLI surface for controlled-drug audit; parsing and formatting only.

Audit commands that find something return a ``failed`` count, which
the CLI maps to exit status 1: a register with balance breaks or
witness gaps is a negative answer, never a success.
"""

from __future__ import annotations

import argparse
from typing import Any

from vetora import controlled_cases, controlled_signoffs
from vetora.cli_branches import add_branch_option
from vetora.cli_dispatch import Spec, dispatch_spec
from vetora.controlled_audit import AuditPeriod, register_extract, witness_audit
from vetora.controlled_export import export_register, verify_register_export
from vetora.controlled_reports import activity_report, waste_audit
from vetora.store import Store


def _period(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--from", dest="from_date", required=True, help="YYYY-MM-DD")
    parser.add_argument("--to", dest="to_date", required=True, help="YYYY-MM-DD")
    parser.add_argument("--sku", help="one controlled medicine")
    add_branch_option(parser, only=True)


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    controlled = commands.add_parser(
        "controlled", help="controlled-drug register audit"
    ).add_subparsers(dest="action", required=True)
    for verb, help_text in (
        ("register", "register extract with running-balance proof"),
        ("witness-audit", "movements without a distinct witness"),
        ("waste", "wasted units by reason/witness and expired stock"),
        ("activity", "actor/witness patterns for review"),
    ):
        _period(controlled.add_parser(verb, help=help_text))
    export = controlled.add_parser("export", help="hash-chained register export")
    _period(export)
    export.add_argument("--format", dest="export_format", choices=("csv", "json"), required=True)
    export.add_argument("--out", dest="out_path", required=True)
    verify = controlled.add_parser("verify", help="verify a register export's hash chain")
    verify.add_argument("--in", dest="in_path", required=True)
    verify.add_argument("--format", dest="export_format", choices=("csv", "json"), required=True)
    opening = controlled.add_parser("investigation-open", help="open a discrepancy case")
    opening.add_argument("--sku", required=True)
    opening.add_argument("--note", required=True)
    opening.add_argument(
        "--variance-units", type=int, help="required unless --stock-count-id supplies it"
    )
    opening.add_argument("--stock-count-id", type=int)
    add_branch_option(opening)
    listing = controlled.add_parser("investigation-list", help="list discrepancy cases")
    listing.add_argument("--status", choices=controlled_cases.INVESTIGATION_STATUSES)
    listing.add_argument("--sku")
    add_branch_option(listing, only=True)
    listing.add_argument("--limit", type=int, default=100)
    for verb, help_text in (
        ("investigation-show", "show a case with its notes timeline"),
        ("investigation-start", "start investigating a case"),
    ):
        controlled.add_parser(verb, help=help_text).add_argument("investigation_id", type=int)
    note = controlled.add_parser("investigation-note", help="add a timeline note")
    note.add_argument("investigation_id", type=int)
    note.add_argument("--note", required=True)
    escalate = controlled.add_parser("investigation-escalate", help="escalate a case")
    escalate.add_argument("investigation_id", type=int)
    escalate.add_argument("--reason", required=True)
    resolve = controlled.add_parser(
        "investigation-resolve", help="resolve a case (manager, not the investigator)"
    )
    resolve.add_argument("investigation_id", type=int)
    resolve.add_argument("--resolution", required=True)
    signoff = controlled.add_parser(
        "signoff", help="two-person reconciliation sign-off (manager signs)"
    )
    signoff.add_argument("--sku", required=True)
    signoff.add_argument("--counted-quantity", type=int, required=True)
    signoff.add_argument("--counted-by", required=True)
    signoff.add_argument("--unit-price", required=True, help="exact decimal per unit")
    signoff.add_argument("--period-start", required=True, help="YYYY-MM-DD")
    signoff.add_argument("--period-end", required=True, help="YYYY-MM-DD")
    add_branch_option(signoff)
    signoffs = controlled.add_parser("signoffs", help="list reconciliation sign-offs")
    signoffs.add_argument("--sku")
    add_branch_option(signoffs, only=True)
    signoffs.add_argument("--limit", type=int, default=100)


_PERIOD_VERBS = {
    "register": register_extract,
    "witness-audit": witness_audit,
    "waste": waste_audit,
    "activity": activity_report,
}
_SPECS: dict[str, Spec] = {
    "investigation-open": (
        controlled_cases.open_investigation,
        ("sku", "note", "variance_units", "branch", "stock_count_id"),
        True,
    ),
    "investigation-list": (
        controlled_cases.list_investigations,
        ("status", "branch", "sku", "limit"),
        False,
    ),
    "investigation-show": (controlled_cases.get_investigation, ("investigation_id",), False),
    "investigation-start": (controlled_cases.start_investigation, ("investigation_id",), True),
    "investigation-note": (
        controlled_cases.add_investigation_note,
        ("investigation_id", "note"),
        True,
    ),
    "investigation-escalate": (
        controlled_cases.escalate_investigation,
        ("investigation_id", "reason"),
        True,
    ),
    "investigation-resolve": (
        controlled_cases.resolve_investigation,
        ("investigation_id", "resolution"),
        True,
    ),
    "signoff": (
        controlled_signoffs.signoff_reconciliation,
        (
            "sku",
            "counted_quantity",
            "counted_by",
            "unit_price",
            "period_start",
            "period_end",
            "branch",
        ),
        True,
    ),
    "signoffs": (controlled_signoffs.list_signoffs, ("branch", "sku", "limit"), False),
}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    if args.command != "controlled":
        return None
    if args.action in _PERIOD_VERBS or args.action == "export":
        period = AuditPeriod(
            from_date=args.from_date,
            to_date=args.to_date,
            branch=args.branch,
            sku=args.sku,
        )
        if args.action == "export":
            return export_register(
                store, period, export_format=args.export_format, out_path=args.out_path
            )
        return _PERIOD_VERBS[args.action](store, period)
    if args.action == "verify":
        return verify_register_export(in_path=args.in_path, export_format=args.export_format)
    spec = _SPECS.get(args.action)
    if spec is None:  # pragma: no cover - argparse restricts actions
        return None
    return dispatch_spec(store, args, spec)
