"""CLI surface for grooming/daycare services; parsing and formatting only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_branches import add_branch_option
from vetora.cli_dispatch import (
    Spec,
    add_animal_argument,
    add_date_argument,
    add_group,
    add_instant_argument,
    add_limit_argument,
    add_status_argument,
    add_status_verbs,
    dispatch_table,
)
from vetora.service_bookings import (
    BOOKING_STATUSES,
    book_service,
    change_booking_status,
    list_service_bookings,
)
from vetora.service_occupancy import service_occupancy
from vetora.service_purchases import (
    PURCHASE_STATUSES,
    buy_package,
    cancel_package_purchase,
    expire_package_purchases,
    list_package_purchases,
)
from vetora.services import (
    SERVICE_KINDS,
    create_service_area,
    create_service_package,
    list_service_areas,
    list_service_packages,
)
from vetora.store import Store

_STATUS_VERBS = {
    "check-in": "checked_in",
    "complete": "completed",
    "cancel": "cancelled",
    "no-show": "no_show",
}


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    area = add_group(commands, "service-area", "grooming and daycare areas")
    add = area.add_parser("add", help="add a service area")
    add.add_argument("--name", required=True)
    add.add_argument("--kind", choices=SERVICE_KINDS, required=True)
    add.add_argument("--capacity", type=int, required=True)
    add.add_argument("--max-weight-grams", type=int)
    add_branch_option(add)
    listing = area.add_parser("list", help="list service areas")
    listing.add_argument("--kind", choices=SERVICE_KINDS)
    listing.add_argument("--active-only", action="store_true")
    add_branch_option(listing, only=True)
    occ = area.add_parser("occupancy", help="peak load per area on a date")
    occ.add_argument("--date", required=True, help="UTC date, YYYY-MM-DD")
    occ.add_argument("--kind", choices=SERVICE_KINDS)
    add_branch_option(occ, only=True)

    package = add_group(commands, "package", "prepaid grooming/daycare session packages")
    add = package.add_parser("add", help="add a session package")
    add.add_argument("--code", required=True)
    add.add_argument("--name", required=True)
    add.add_argument("--kind", choices=SERVICE_KINDS, required=True)
    add.add_argument("--sessions", type=int, required=True, dest="sessions_total")
    add.add_argument("--validity-days", type=int, required=True)
    add.add_argument("--price-code")
    listing = package.add_parser("list", help="list session packages")
    listing.add_argument("--kind", choices=SERVICE_KINDS)
    listing.add_argument("--active-only", action="store_true")

    purchase = add_group(commands, "package-purchase", "packages bought for an animal")
    buy = purchase.add_parser("buy", help="buy a package for an animal")
    add_animal_argument(buy, required=True)
    buy.add_argument("--package-code", required=True)
    buy.add_argument("--purchased-on", help="YYYY-MM-DD (default today, UTC)")
    listing = purchase.add_parser("list", help="list package purchases")
    add_animal_argument(listing)
    add_status_argument(listing, PURCHASE_STATUSES)
    add_limit_argument(listing)
    cancel = purchase.add_parser("cancel", help="cancel an unused purchase")
    cancel.add_argument("purchase_id", type=int)
    expire = purchase.add_parser("expire", help="expire purchases past validity")
    add_date_argument(expire, "--as-of", required=True)

    booking = add_group(commands, "service-booking", "grooming and daycare bookings")
    book = booking.add_parser("book", help="book a grooming/daycare session")
    add_animal_argument(book, required=True)
    book.add_argument("--area-id", type=int, required=True)
    add_instant_argument(book, "--starts-at", required=True)
    add_instant_argument(book, "--ends-at", required=True)
    book.add_argument("--package-purchase-id", type=int)
    book.add_argument("--notes")
    listing = booking.add_parser("list", help="list service bookings")
    add_animal_argument(listing)
    listing.add_argument("--area-id", type=int)
    add_status_argument(listing, BOOKING_STATUSES)
    listing.add_argument("--date", help="UTC date the booking overlaps, YYYY-MM-DD")
    add_branch_option(listing, only=True)
    add_limit_argument(listing)
    add_status_verbs(booking, _STATUS_VERBS, id_dest="booking_id", noun="a booking", at=True)


_SPECS: dict[tuple[str, str], Spec] = {
    ("service-area", "add"): (
        create_service_area,
        ("name", "kind", "capacity", "max_weight_grams", "branch"),
        True,
    ),
    ("service-area", "list"): (
        list_service_areas,
        ("kind", "branch", "active_only"),
        False,
    ),
    ("service-area", "occupancy"): (
        service_occupancy,
        ("date", "kind", "branch"),
        False,
    ),
    ("package", "add"): (
        create_service_package,
        ("code", "name", "kind", "sessions_total", "validity_days", "price_code"),
        True,
    ),
    ("package", "list"): (list_service_packages, ("kind", "active_only"), False),
    ("package-purchase", "buy"): (
        buy_package,
        ("animal_id", "package_code", "purchased_on"),
        True,
    ),
    ("package-purchase", "list"): (
        list_package_purchases,
        ("animal_id", "status", "limit"),
        False,
    ),
    ("package-purchase", "cancel"): (
        cancel_package_purchase,
        ("purchase_id",),
        True,
    ),
    ("package-purchase", "expire"): (expire_package_purchases, ("as_of",), True),
    ("service-booking", "book"): (
        book_service,
        ("animal_id", "area_id", "starts_at", "ends_at", "package_purchase_id", "notes"),
        True,
    ),
    ("service-booking", "list"): (
        list_service_bookings,
        ("animal_id", "area_id", "status", "date", "branch", "limit"),
        False,
    ),
    **{
        ("service-booking", verb): (
            change_booking_status,
            ("booking_id", "target_status", "at"),
            True,
        )
        for verb in _STATUS_VERBS
    },
}
_RENAMES = {
    ("service-area", "occupancy"): {"date": "on_date"},
    ("service-booking", "list"): {"date": "overlapping_date"},
    **{("service-booking", verb): {"target_status": "new_status"} for verb in _STATUS_VERBS},
}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    return dispatch_table(store, args, _SPECS, _RENAMES)
