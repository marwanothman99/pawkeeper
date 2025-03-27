"""CLI surface for suppliers and purchase orders; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_branches import add_branch_option
from vetora.cli_dispatch import (
    Spec,
    add_group,
    add_limit_argument,
    add_status_argument,
    dispatch_table,
)
from vetora.procurement import (
    PO_STATUSES,
    add_purchase_order_line,
    approve_purchase_order,
    cancel_purchase_order,
    create_purchase_order,
    get_purchase_order,
    list_purchase_orders,
    remove_purchase_order_line,
    submit_purchase_order,
)
from vetora.procurement_receipt import (
    generate_purchase_order,
    receive_purchase_order,
    reorder_report,
)
from vetora.procurement_suppliers import create_supplier, deactivate_supplier, list_suppliers
from vetora.store import Store


def _order_id(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("order_id", type=int)


def _sku_quantity(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--sku", required=True)
    parser.add_argument("--quantity", type=int, required=True)


def _supplier_expected_notes(parser: argparse.ArgumentParser, expected_help: str) -> None:
    parser.add_argument("--supplier", required=True, help="supplier code")
    parser.add_argument("--expected-on", help=expected_help)
    parser.add_argument("--notes")


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    supplier = add_group(commands, "supplier", "medicine suppliers")
    add = supplier.add_parser("add", help="register a supplier")
    for flag in ("--code", "--name"):
        add.add_argument(flag, required=True)
    for flag in ("--email", "--phone"):
        add.add_argument(flag)
    add.add_argument("--lead-time-days", type=int, default=0)
    supplier.add_parser("list", help="list suppliers").add_argument(
        "--active-only", action="store_true"
    )
    supplier.add_parser("deactivate", help="deactivate a supplier").add_argument("code")

    order = add_group(commands, "purchase-order", "purchase orders for stock")
    create = order.add_parser("create", help="draft a purchase order")
    _supplier_expected_notes(create, "YYYY-MM-DD")
    add_branch_option(create)
    add_line = order.add_parser("add-line", help="add a medicine line to a draft")
    _order_id(add_line)
    _sku_quantity(add_line)
    add_line.add_argument("--unit-cost", required=True, help="decimal, e.g. 1.25")
    remove_line = order.add_parser("remove-line", help="remove a line from a draft")
    _order_id(remove_line)
    remove_line.add_argument("--sku", required=True)
    listing = order.add_parser("list", help="list purchase orders, newest first")
    add_status_argument(listing, PO_STATUSES)
    listing.add_argument("--supplier", help="supplier code")
    add_branch_option(listing, only=True)
    add_limit_argument(listing)
    for verb, help_text in (
        ("show", "show one order with its lines"),
        ("submit", "submit a draft for approval"),
        ("approve", "approve a submitted order"),
    ):
        _order_id(order.add_parser(verb, help=help_text))
    cancel = order.add_parser("cancel", help="cancel an order before receipt")
    _order_id(cancel)
    cancel.add_argument("--reason")
    receive = order.add_parser("receive", help="receive goods against an approved order")
    _order_id(receive)
    _sku_quantity(receive)
    receive.add_argument("--lot", required=True)
    receive.add_argument("--expires-on", required=True, help="YYYY-MM-DD, in the future")
    receive.add_argument("--witness", help="required for controlled medicines")
    reorder = order.add_parser("reorder", help="medicines at or below reorder level")
    add_branch_option(reorder, only=True)
    reorder.add_argument("--supplier", help="only this supplier's preferred medicines")
    generate = order.add_parser("generate", help="draft an order from the reorder report")
    _supplier_expected_notes(generate, "YYYY-MM-DD (default: today + lead time)")
    generate.add_argument("--unit-cost", required=True, help="estimated decimal cost per unit")
    add_branch_option(generate)


_SPECS: dict[tuple[str, str], Spec] = {
    ("supplier", "add"): (
        create_supplier,
        ("code", "name", "email", "phone", "lead_time_days"),
        True,
    ),
    ("supplier", "list"): (list_suppliers, ("active_only",), False),
    ("supplier", "deactivate"): (deactivate_supplier, ("code",), True),
    ("purchase-order", "create"): (
        create_purchase_order,
        ("supplier", "branch", "expected_on", "notes"),
        True,
    ),
    ("purchase-order", "add-line"): (
        add_purchase_order_line,
        ("order_id", "sku", "quantity", "unit_cost"),
        True,
    ),
    ("purchase-order", "remove-line"): (remove_purchase_order_line, ("order_id", "sku"), True),
    ("purchase-order", "list"): (
        list_purchase_orders,
        ("status", "supplier", "branch", "limit"),
        False,
    ),
    ("purchase-order", "show"): (get_purchase_order, ("order_id",), False),
    ("purchase-order", "submit"): (submit_purchase_order, ("order_id",), True),
    ("purchase-order", "approve"): (approve_purchase_order, ("order_id",), True),
    ("purchase-order", "cancel"): (cancel_purchase_order, ("order_id", "reason"), True),
    ("purchase-order", "receive"): (
        receive_purchase_order,
        ("order_id", "sku", "lot", "expires_on", "quantity", "witness"),
        True,
    ),
    ("purchase-order", "reorder"): (reorder_report, ("branch", "supplier"), False),
    ("purchase-order", "generate"): (
        generate_purchase_order,
        ("supplier", "unit_cost", "branch", "expected_on", "notes"),
        True,
    ),
}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    return dispatch_table(store, args, _SPECS)
