"""CLI surface for laboratory orders; parsing and formatting only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora import lab as lab_domain
from vetora.cli_dispatch import Spec, dispatch_table
from vetora.store import Store


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    lab = commands.add_parser("lab", help="laboratory orders and results").add_subparsers(
        dest="action", required=True
    )
    order = lab.add_parser("order", help="order a laboratory test")
    order.add_argument("--animal-id", type=int, required=True)
    order.add_argument("--test-name", required=True)
    order.add_argument("--sample-type", required=True)
    order.add_argument("--ordered-by", type=int, required=True)
    order.add_argument("--visit-id", type=int)
    order.add_argument("--priority", choices=lab_domain.LAB_PRIORITIES, default="routine")
    order.add_argument("--ordered-at", help="ISO-8601 with timezone")
    listing = lab.add_parser("list", help="list lab orders, urgent first")
    listing.add_argument("--animal-id", type=int)
    listing.add_argument("--status", choices=lab_domain.LAB_STATUSES)
    listing.add_argument("--priority", choices=lab_domain.LAB_PRIORITIES)
    listing.add_argument("--limit", type=int, default=200)
    show = lab.add_parser("show", help="show an order with its results")
    show.add_argument("order_id", type=int)
    collect = lab.add_parser("collect", help="mark the sample collected")
    collect.add_argument("order_id", type=int)
    collect.add_argument("--collected-at", help="ISO-8601 with timezone")
    cancel = lab.add_parser("cancel", help="cancel an order before results")
    cancel.add_argument("order_id", type=int)
    result = lab.add_parser("result", help="record one analyte result")
    result.add_argument("order_id", type=int)
    result.add_argument("--analyte", required=True)
    result.add_argument("--value", required=True)
    result.add_argument("--resulted-by", type=int, required=True)
    result.add_argument("--numeric-value", type=float)
    result.add_argument("--unit")
    result.add_argument("--reference-low", type=float)
    result.add_argument("--reference-high", type=float)
    result.add_argument("--abnormal", action="store_true", help="for non-numeric results")
    result.add_argument("--resulted-at", help="ISO-8601 with timezone")
    abnormal = lab.add_parser("abnormal", help="list non-normal results")
    abnormal.add_argument("--limit", type=int, default=200)


_SPECS: dict[tuple[str, str], Spec] = {
    ("lab", "order"): (
        lab_domain.order_lab_test,
        (
            "animal_id",
            "test_name",
            "sample_type",
            "ordered_by",
            "visit_id",
            "priority",
            "ordered_at",
        ),
        True,
    ),
    ("lab", "list"): (
        lab_domain.list_lab_orders,
        ("animal_id", "status", "priority", "limit"),
        False,
    ),
    ("lab", "show"): (lab_domain.lab_order_detail, ("order_id",), False),
    ("lab", "collect"): (
        lab_domain.collect_lab_sample,
        ("order_id", "collected_at"),
        True,
    ),
    ("lab", "cancel"): (lab_domain.cancel_lab_order, ("order_id",), True),
    ("lab", "result"): (
        lab_domain.add_lab_result,
        (
            "order_id",
            "analyte",
            "value",
            "resulted_by",
            "numeric_value",
            "unit",
            "reference_low",
            "reference_high",
            "abnormal",
            "resulted_at",
        ),
        True,
    ),
    ("lab", "abnormal"): (lab_domain.abnormal_results, ("limit",), False),
}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    return dispatch_table(store, args, _SPECS)
