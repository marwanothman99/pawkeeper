"""Grooming and daycare: service areas and session packages.

An area is one branch's grooming salon or daycare room, holding up
to ``capacity`` animals at once (the booking rules live in
``vetora.service_bookings``). A package is a prepaid bundle of
sessions of one kind, valid for ``validity_days`` counting the
purchase day; purchases against it live in
``vetora.service_purchases``. Areas belong to a branch (names
unique per branch); packages are network-wide.
"""

from __future__ import annotations

from typing import Any

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import insert_or_conflict, now_iso, row_dict
from vetora.errors import NotFoundError, ValidationError
from vetora.prices import require_active_price_item
from vetora.store import Store
from vetora.validation import (
    require_actor,
    require_choice,
    require_positive_id,
    require_text,
)

SERVICE_KINDS = ("grooming", "daycare")
MAX_CAPACITY = 500
MAX_SESSIONS = 1000
MAX_VALIDITY_DAYS = 3650

_AREA_SELECT = (
    "SELECT a.id, a.branch_id, b.code AS branch_code, a.name, a.kind,"
    " a.capacity, a.max_weight_grams, a.active, a.created_at"
    " FROM service_areas a JOIN branches b ON b.id = a.branch_id"
)
_PACKAGE_SELECT = (
    "SELECT id, code, name, kind, sessions_total, price_code,"
    " validity_days, active, created_at FROM service_packages"
)


def _bounded(value: int, *, field: str, maximum: int) -> int:
    if isinstance(value, bool) or not 1 <= value <= maximum:
        raise ValidationError(f"{field} must be between 1 and {maximum}")
    return value


def create_service_area(
    store: Store,
    *,
    actor: str,
    name: str,
    kind: str,
    capacity: int,
    max_weight_grams: int | None = None,
    active: bool = True,
    branch: str | int | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    clean_name = require_text(name, field="service area name", max_length=80)
    require_choice(kind, SERVICE_KINDS, field="kind")
    _bounded(capacity, field="capacity", maximum=MAX_CAPACITY)
    if max_weight_grams is not None and max_weight_grams <= 0:
        raise ValidationError("max weight must be a positive number of grams")
    with store.transaction():
        site = resolve_branch(store, branch, require_active=True)
        area_id = insert_or_conflict(
            store,
            "INSERT INTO service_areas (branch_id, name, kind, capacity,"
            " max_weight_grams, active, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                site["id"],
                clean_name,
                kind,
                capacity,
                max_weight_grams,
                1 if active else 0,
                now_iso(),
            ),
            conflict=f"branch {site['code']} already has a service area named {clean_name}",
        )
        store.audit(actor, "create", "service_area", area_id, f"{kind} {clean_name}", now_iso())
    return get_service_area(store, area_id)


def get_service_area(store: Store, area_id: int) -> dict[str, Any]:
    require_positive_id(area_id, field="service area id")
    row = store.connection.execute(_AREA_SELECT + " WHERE a.id = ?", (area_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"service area {area_id} does not exist")
    area = row_dict(row)
    area["active"] = bool(area["active"])
    return area


def list_service_areas(
    store: Store,
    *,
    kind: str | None = None,
    branch: str | int | None = None,
    active_only: bool = False,
) -> list[dict[str, Any]]:
    require_choice(kind, SERVICE_KINDS, field="kind")
    branch_id = branch_filter_id(store, branch)
    rows = store.connection.execute(
        _AREA_SELECT + " WHERE (? IS NULL OR a.kind = ?)"
        " AND (? IS NULL OR a.branch_id = ?) AND (? = 0 OR a.active = 1)"
        " ORDER BY b.code, a.kind, a.name, a.id",
        (kind, kind, branch_id, branch_id, 1 if active_only else 0),
    ).fetchall()
    areas = [row_dict(row) for row in rows]
    for area in areas:
        area["active"] = bool(area["active"])
    return areas


def create_service_package(
    store: Store,
    *,
    actor: str,
    code: str,
    name: str,
    kind: str,
    sessions_total: int,
    validity_days: int,
    price_code: str | None = None,
    active: bool = True,
) -> dict[str, Any]:
    actor = require_actor(actor)
    clean_code = require_text(code, field="package code", max_length=64).upper()
    clean_name = require_text(name, field="package name", max_length=200)
    require_choice(kind, SERVICE_KINDS, field="kind")
    _bounded(sessions_total, field="sessions total", maximum=MAX_SESSIONS)
    _bounded(validity_days, field="validity days", maximum=MAX_VALIDITY_DAYS)
    with store.transaction():
        clean_price = None
        if price_code is not None:
            clean_price = str(require_active_price_item(store, price_code)["code"])
        package_id = insert_or_conflict(
            store,
            "INSERT INTO service_packages (code, name, kind, sessions_total,"
            " price_code, validity_days, active, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                clean_code,
                clean_name,
                kind,
                sessions_total,
                clean_price,
                validity_days,
                1 if active else 0,
                now_iso(),
            ),
            conflict=f"package code {clean_code} already exists",
        )
        store.audit(actor, "create", "service_package", package_id, clean_code, now_iso())
    return get_service_package(store, clean_code)


def get_service_package(store: Store, code: str) -> dict[str, Any]:
    clean_code = require_text(code, field="package code", max_length=64).upper()
    row = store.connection.execute(_PACKAGE_SELECT + " WHERE code = ?", (clean_code,)).fetchone()
    if row is None:
        raise NotFoundError(f"package code {clean_code} does not exist")
    package = row_dict(row)
    package["active"] = bool(package["active"])
    return package


def list_service_packages(
    store: Store, *, kind: str | None = None, active_only: bool = False
) -> list[dict[str, Any]]:
    require_choice(kind, SERVICE_KINDS, field="kind")
    rows = store.connection.execute(
        _PACKAGE_SELECT + " WHERE (? IS NULL OR kind = ?) AND (? = 0 OR active = 1)"
        " ORDER BY kind, code",
        (kind, kind, 1 if active_only else 0),
    ).fetchall()
    packages = [row_dict(row) for row in rows]
    for package in packages:
        package["active"] = bool(package["active"])
    return packages
