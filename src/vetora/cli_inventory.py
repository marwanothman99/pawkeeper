"""CLI surface for medicine inventory; parsing and formatting only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_branches import add_branch_option
from vetora.cli_dispatch import Spec, dispatch_table
from vetora.inventory import create_medicine, list_medicines
from vetora.procurement_suppliers import set_medicine_supplier
from vetora.stock import adjust_stock, dispense, receive_stock
from vetora.stock_counts import (
    COUNT_STATUSES,
    cancel_stock_count,
    complete_stock_count,
    list_stock_counts,
    record_counted_quantity,
    start_stock_count,
    stock_count_lines,
)
from vetora.stock_ledger import (
    controlled_register,
    expiring_batches,
    list_batches,
    movement_history,
)
from vetora.stock_transfer import transfer_stock
from vetora.store import Store


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    medicine = commands.add_parser("medicine", help="medicine inventory").add_subparsers(
        dest="action", required=True
    )
    add = medicine.add_parser("add", help="register a medicine")
    add.add_argument("--sku", required=True)
    add.add_argument("--name", required=True)
    add.add_argument("--unit", required=True, help="e.g. tablets, ml, vials")
    add.add_argument("--controlled", action="store_true")
    add.add_argument("--reorder-level", type=int, default=0)
    set_supplier = medicine.add_parser(
        "set-supplier", help="set or clear a medicine's preferred supplier"
    )
    set_supplier.add_argument("--sku", required=True)
    set_supplier.add_argument("--supplier", help="supplier code")
    set_supplier.add_argument("--clear", action="store_true")
    listing = medicine.add_parser("list", help="list medicines with stock levels")
    listing.add_argument("--low-stock-only", action="store_true")
    listing.add_argument("--branch", help="totals for this branch code only")
    receive = medicine.add_parser("receive", help="receive stock into a batch")
    receive.add_argument("--sku", required=True)
    receive.add_argument("--lot", required=True)
    receive.add_argument("--expires-on", required=True, help="YYYY-MM-DD")
    receive.add_argument("--quantity", type=int, required=True)
    receive.add_argument("--reason", default="delivery")
    receive.add_argument("--witness")
    add_branch_option(receive)
    dispensing = medicine.add_parser("dispense", help="dispense FEFO to an animal")
    dispensing.add_argument("--sku", required=True)
    dispensing.add_argument("--quantity", type=int, required=True)
    dispensing.add_argument("--animal-id", type=int, required=True)
    dispensing.add_argument("--visit-id", type=int)
    dispensing.add_argument("--reason", default="treatment")
    dispensing.add_argument("--witness")
    dispensing.add_argument("--branch", help="branch code (default: visit branch or MAIN)")
    adjust = medicine.add_parser("adjust", help="waste, return or correction on one batch")
    adjust.add_argument("--sku", required=True)
    adjust.add_argument("--lot", required=True)
    adjust.add_argument("--delta", type=int, required=True)
    adjust.add_argument("--kind", choices=("adjust", "waste", "return"), required=True)
    adjust.add_argument("--reason", required=True)
    adjust.add_argument("--witness")
    add_branch_option(adjust)
    batches = medicine.add_parser("batches", help="list batches for a medicine")
    batches.add_argument("--sku", required=True)
    add_branch_option(batches, only=True)
    expiring = medicine.add_parser("expiring", help="batches expiring within N days")
    expiring.add_argument("--within-days", type=int, required=True)
    add_branch_option(expiring, only=True)
    history = medicine.add_parser("history", help="movement history for a medicine")
    history.add_argument("--sku", required=True)
    history.add_argument("--limit", type=int, default=200)
    transfer = medicine.add_parser("transfer", help="transfer stock between branches")
    transfer.add_argument("--sku", required=True)
    transfer.add_argument("--quantity", type=int, required=True)
    transfer.add_argument("--from-branch", required=True, help="source branch code")
    transfer.add_argument("--to-branch", required=True, help="destination branch code")
    transfer.add_argument("--reason", default="branch transfer")
    transfer.add_argument("--witness", help="required for controlled medicines")
    register = medicine.add_parser("register", help="controlled-drug register")
    register.add_argument("--sku")
    add_branch_option(register, only=True)
    register.add_argument("--limit", type=int, default=200)

    count = commands.add_parser("stock-count", help="physical stock counts").add_subparsers(
        dest="action", required=True
    )
    start = count.add_parser("start", help="snapshot expected quantities")
    start.add_argument("--counted-on", required=True, help="YYYY-MM-DD")
    add_branch_option(start)
    listing = count.add_parser("list", help="list stock counts")
    listing.add_argument("--status", choices=COUNT_STATUSES)
    add_branch_option(listing, only=True)
    listing.add_argument("--limit", type=int, default=50)
    lines = count.add_parser("lines", help="count lines with variances")
    lines.add_argument("count_id", type=int)
    record = count.add_parser("record", help="record a counted quantity")
    record.add_argument("count_id", type=int)
    record.add_argument("--sku", required=True)
    record.add_argument("--lot", required=True)
    record.add_argument("--quantity", type=int, required=True)
    complete = count.add_parser("complete", help="apply variances as adjustments")
    complete.add_argument("count_id", type=int)
    complete.add_argument("--witness", help="required for controlled variances")
    cancel = count.add_parser("cancel", help="cancel an open count")
    cancel.add_argument("count_id", type=int)


_SPECS: dict[tuple[str, str], Spec] = {
    ("medicine", "add"): (
        create_medicine,
        ("sku", "name", "unit", "controlled", "reorder_level"),
        True,
    ),
    ("medicine", "set-supplier"): (set_medicine_supplier, ("sku", "supplier", "clear"), True),
    ("medicine", "list"): (list_medicines, ("low_stock_only", "branch"), False),
    ("medicine", "receive"): (
        receive_stock,
        ("sku", "lot", "expires_on", "quantity", "reason", "witness", "branch"),
        True,
    ),
    ("medicine", "dispense"): (
        dispense,
        ("sku", "quantity", "animal_id", "visit_id", "reason", "witness", "branch"),
        True,
    ),
    ("medicine", "adjust"): (
        adjust_stock,
        ("sku", "lot", "delta", "kind", "reason", "witness", "branch"),
        True,
    ),
    ("medicine", "transfer"): (
        transfer_stock,
        ("sku", "quantity", "from_branch", "to_branch", "reason", "witness"),
        True,
    ),
    ("medicine", "batches"): (list_batches, ("sku", "branch"), False),
    ("medicine", "expiring"): (expiring_batches, ("within_days", "branch"), False),
    ("medicine", "history"): (movement_history, ("sku", "limit"), False),
    ("medicine", "register"): (controlled_register, ("sku", "limit", "branch"), False),
    ("stock-count", "start"): (start_stock_count, ("counted_on", "branch"), True),
    ("stock-count", "list"): (
        list_stock_counts,
        ("status", "limit", "branch"),
        False,
    ),
    ("stock-count", "lines"): (stock_count_lines, ("count_id",), False),
    ("stock-count", "record"): (
        record_counted_quantity,
        ("count_id", "sku", "lot", "quantity"),
        True,
    ),
    ("stock-count", "complete"): (complete_stock_count, ("count_id", "witness"), True),
    ("stock-count", "cancel"): (cancel_stock_count, ("count_id",), True),
}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    return dispatch_table(store, args, _SPECS)
