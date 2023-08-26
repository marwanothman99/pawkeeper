"""CLI surface for medicine inventory; parsing and formatting only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.inventory import create_medicine, list_medicines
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
    receive.add_argument("--branch", help="branch code (default MAIN)")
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
    adjust.add_argument("--branch", help="branch code (default MAIN)")
    batches = medicine.add_parser("batches", help="list batches for a medicine")
    batches.add_argument("--sku", required=True)
    batches.add_argument("--branch", help="only this branch code")
    expiring = medicine.add_parser("expiring", help="batches expiring within N days")
    expiring.add_argument("--within-days", type=int, required=True)
    expiring.add_argument("--branch", help="only this branch code")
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
    register.add_argument("--branch", help="only this branch code")
    register.add_argument("--limit", type=int, default=200)

    count = commands.add_parser("stock-count", help="physical stock counts").add_subparsers(
        dest="action", required=True
    )
    start = count.add_parser("start", help="snapshot expected quantities")
    start.add_argument("--counted-on", required=True, help="YYYY-MM-DD")
    start.add_argument("--branch", help="branch code (default MAIN)")
    listing = count.add_parser("list", help="list stock counts")
    listing.add_argument("--status", choices=COUNT_STATUSES)
    listing.add_argument("--branch", help="only this branch code")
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


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    if args.command == "stock-count":
        return _handle_count(store, args)
    if args.command != "medicine":
        return None
    if args.action == "add":
        return create_medicine(
            store,
            actor=args.actor,
            sku=args.sku,
            name=args.name,
            unit=args.unit,
            controlled=args.controlled,
            reorder_level=args.reorder_level,
        )
    if args.action == "list":
        return list_medicines(store, low_stock_only=args.low_stock_only, branch=args.branch)
    if args.action == "receive":
        return receive_stock(
            store,
            actor=args.actor,
            sku=args.sku,
            lot=args.lot,
            expires_on=args.expires_on,
            quantity=args.quantity,
            reason=args.reason,
            witness=args.witness,
            branch=args.branch,
        )
    if args.action == "dispense":
        return dispense(
            store,
            actor=args.actor,
            sku=args.sku,
            quantity=args.quantity,
            animal_id=args.animal_id,
            visit_id=args.visit_id,
            reason=args.reason,
            witness=args.witness,
            branch=args.branch,
        )
    if args.action == "adjust":
        return adjust_stock(
            store,
            actor=args.actor,
            sku=args.sku,
            lot=args.lot,
            delta=args.delta,
            kind=args.kind,
            reason=args.reason,
            witness=args.witness,
            branch=args.branch,
        )
    if args.action == "transfer":
        return transfer_stock(
            store,
            actor=args.actor,
            sku=args.sku,
            quantity=args.quantity,
            from_branch=args.from_branch,
            to_branch=args.to_branch,
            reason=args.reason,
            witness=args.witness,
        )
    if args.action == "batches":
        return list_batches(store, sku=args.sku, branch=args.branch)
    if args.action == "expiring":
        return expiring_batches(store, within_days=args.within_days, branch=args.branch)
    if args.action == "history":
        return movement_history(store, sku=args.sku, limit=args.limit)
    return controlled_register(store, sku=args.sku, limit=args.limit, branch=args.branch)


def _handle_count(store: Store, args: argparse.Namespace) -> Any:
    if args.action == "start":
        return start_stock_count(
            store, actor=args.actor, counted_on=args.counted_on, branch=args.branch
        )
    if args.action == "list":
        return list_stock_counts(store, status=args.status, limit=args.limit, branch=args.branch)
    if args.action == "lines":
        return stock_count_lines(store, count_id=args.count_id)
    if args.action == "record":
        return record_counted_quantity(
            store,
            actor=args.actor,
            count_id=args.count_id,
            sku=args.sku,
            lot=args.lot,
            quantity=args.quantity,
        )
    if args.action == "complete":
        return complete_stock_count(
            store, actor=args.actor, count_id=args.count_id, witness=args.witness
        )
    return cancel_stock_count(store, actor=args.actor, count_id=args.count_id)
