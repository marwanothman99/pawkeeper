"""Equipment assets: the machines a practice network maintains.

An asset belongs to one branch and optionally to a room at that
branch; naming a room without a branch means the room's branch.
Its serial number, when recorded, is unique across the network -
one physical unit, one register entry. Cold-chain assets carry a
storage range in tenths of a degree, both bounds or neither, which
temperature logs are judged against.

Status is ``in_service``, ``out_of_service`` or ``retired`` (final).
A failed maintenance record and a critical fault take an asset out
of service (see ``equipment_records`` / ``equipment_faults``); only
a passing record - or a manual return when neither a failure nor an
open critical fault stands - puts it back. Retiring refuses while
faults are open and deactivates the asset's schedules in the same
transaction, so a retired asset accrues no overdue work and takes
no new schedules, records, faults or temperature logs.
"""

from __future__ import annotations

import sqlite3
from datetime import date

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import audit_now, fetch_filtered, insert_audited, now_iso, result_getter
from vetora.errors import ConflictError, InvalidStateError, ValidationError
from vetora.registry import get_room
from vetora.results_equipment import EquipmentAsset, asset_from_row
from vetora.store import Store
from vetora.validation import (
    escape_like,
    optional_text,
    parse_date,
    parse_signed_tenths,
    past_instant_or_now,
    require_actor,
    require_choice,
    require_not_future,
    require_text,
)

ASSET_CATEGORIES = (
    "anaesthesia",
    "imaging",
    "lab",
    "surgical",
    "sterilisation",
    "monitoring",
    "other",
)
ASSET_STATUSES = ("in_service", "out_of_service", "retired")
TASK_TYPES = ("service", "calibration", "safety_test", "cleaning")
RECORD_RESULTS = ("pass", "fail", "conditional")
FAULT_SEVERITIES = ("low", "medium", "high", "critical")
FAULT_STATUSES = ("open", "in_progress", "resolved")

ASSET_SELECT = (
    "SELECT a.id, a.branch_id, br.code AS branch_code, a.room_id,"
    " r.name AS room_name, a.name, a.category, a.manufacturer, a.model,"
    " a.serial_number, a.acquired_on, a.warranty_until, a.status,"
    " a.location, a.storage_min_tenths, a.storage_max_tenths, a.notes,"
    " a.status_reason, a.retired_at, a.created_by, a.created_at"
    " FROM equipment_assets a JOIN branches br ON br.id = a.branch_id"
    " LEFT JOIN rooms r ON r.id = a.room_id"
)

get_equipment_asset = result_getter(ASSET_SELECT, "a", "equipment asset", asset_from_row)


def require_asset_usable(asset: EquipmentAsset, *, what: str) -> None:
    """A retired asset takes no new maintenance work of any kind."""
    if asset["status"] == "retired":
        raise InvalidStateError(f"equipment asset {asset['id']} is retired; no new {what}")


def storage_range(
    storage_min_c: str | None, storage_max_c: str | None
) -> tuple[int | None, int | None]:
    """A storage range in tenths: both bounds or neither, min below max."""
    if (storage_min_c is None) != (storage_max_c is None):
        raise ValidationError("give both storage minimum and maximum, or neither")
    if storage_min_c is None or storage_max_c is None:
        return None, None
    low = parse_signed_tenths(storage_min_c, field="storage minimum c")
    high = parse_signed_tenths(storage_max_c, field="storage maximum c")
    if low >= high:
        raise ValidationError("storage minimum must be below storage maximum")
    return low, high


def _dates(acquired_on: str, warranty_until: str | None) -> tuple[date, date | None]:
    acquired = require_not_future(parse_date(acquired_on, field="acquired on"), field="acquired on")
    warranty = parse_date(warranty_until, field="warranty until") if warranty_until else None
    if warranty is not None and warranty < acquired:
        raise ValidationError("warranty until must not be before acquired on")
    return acquired, warranty


def _room_branch(
    store: Store, branch: str | int | None, room_id: int | None
) -> tuple[int, int | None]:
    """The asset's branch and room, refusing a room at another branch."""
    room = get_room(store, room_id) if room_id is not None else None
    if branch is None and room is not None:
        site = resolve_branch(store, room["branch_id"], require_active=True)
    else:
        site = resolve_branch(store, branch, require_active=True)
    if room is not None and room["branch_id"] != site["id"]:
        raise ValidationError(
            f"room {room['name']} is at branch {room['branch_code']},"
            f" not {site['code']}; an asset's room is at its own branch"
        )
    return site["id"], room_id


def create_equipment_asset(
    store: Store,
    *,
    actor: str,
    name: str,
    category: str,
    acquired_on: str,
    branch: str | int | None = None,
    room_id: int | None = None,
    manufacturer: str | None = None,
    model: str | None = None,
    serial_number: str | None = None,
    warranty_until: str | None = None,
    location: str | None = None,
    storage_min_c: str | None = None,
    storage_max_c: str | None = None,
    notes: str | None = None,
) -> EquipmentAsset:
    actor = require_actor(actor)
    clean_name = require_text(name, field="name", max_length=160)
    require_choice(category, ASSET_CATEGORIES, field="category")
    acquired, warranty = _dates(acquired_on, warranty_until)
    low, high = storage_range(storage_min_c, storage_max_c)
    serial = optional_text(serial_number, field="serial number", max_length=80)
    with store.transaction():
        branch_id, room = _room_branch(store, branch, room_id)
        asset_id = insert_audited(
            store,
            "INSERT INTO equipment_assets (branch_id, room_id, name, category,"
            " manufacturer, model, serial_number, acquired_on, warranty_until,"
            " location, storage_min_tenths, storage_max_tenths, notes,"
            " created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                branch_id,
                room,
                clean_name,
                category,
                optional_text(manufacturer, field="manufacturer", max_length=120),
                optional_text(model, field="model", max_length=120),
                serial,
                acquired.isoformat(),
                warranty.isoformat() if warranty else None,
                optional_text(location, field="location", max_length=160),
                low,
                high,
                optional_text(notes, field="notes", max_length=1000),
                actor,
                now_iso(),
            ),
            actor=actor,
            action="create",
            entity="equipment_asset",
            detail=f"{category} {clean_name}",
            conflict=f"an equipment asset with serial number {serial} already exists",
        )
    return get_equipment_asset(store, asset_id)


def list_equipment_assets(
    store: Store,
    *,
    branch: str | int | None = None,
    category: str | None = None,
    status: str | None = None,
    room_id: int | None = None,
    search: str | None = None,
    limit: int = 200,
) -> list[EquipmentAsset]:
    require_choice(category, ASSET_CATEGORIES, field="category", include_value=False)
    require_choice(status, ASSET_STATUSES, field="status", include_value=False)
    if room_id is not None:
        get_room(store, room_id)
    pattern = f"%{escape_like(search.strip())}%" if search and search.strip() else None
    return fetch_filtered(
        store,
        ASSET_SELECT,
        {
            "branch_id": ("a.branch_id = :branch_id", branch_filter_id(store, branch)),
            "category": ("a.category = :category", category),
            "status": ("a.status = :status", status),
            "room_id": ("a.room_id = :room_id", room_id),
            "search": (
                "(a.name LIKE :search ESCAPE '\\' OR a.serial_number LIKE :search ESCAPE '\\'"
                " OR a.manufacturer LIKE :search ESCAPE '\\'"
                " OR a.model LIKE :search ESCAPE '\\')",
                pattern,
            ),
        },
        order="a.branch_id, a.category, a.name, a.id",
        convert=asset_from_row,
        limit=limit,
    )


def update_equipment_asset(
    store: Store,
    *,
    actor: str,
    asset_id: int,
    name: str | None = None,
    manufacturer: str | None = None,
    model: str | None = None,
    serial_number: str | None = None,
    warranty_until: str | None = None,
    clear_warranty: bool = False,
    room_id: int | None = None,
    clear_room: bool = False,
    location: str | None = None,
    storage_min_c: str | None = None,
    storage_max_c: str | None = None,
    clear_storage_range: bool = False,
    notes: str | None = None,
) -> EquipmentAsset:
    """Amend an asset's register details; ``None`` leaves a field alone.

    An empty string clears a text field; warranty, room and storage
    range clear through their explicit flags, so omitting a flag can
    never silently drop them. A retired asset is a closed record.
    """
    actor = require_actor(actor)
    if clear_warranty and warranty_until is not None:
        raise ValidationError("give a warranty date or clear it, not both")
    if clear_room and room_id is not None:
        raise ValidationError("give a room or clear it, not both")
    if clear_storage_range and (storage_min_c is not None or storage_max_c is not None):
        raise ValidationError("give a storage range or clear it, not both")
    with store.transaction():
        asset = get_equipment_asset(store, asset_id)
        require_asset_usable(asset, what="updates")
        updates: dict[str, object] = {}
        if name is not None:
            updates["name"] = require_text(name, field="name", max_length=160)
        for field, value, length in (
            ("manufacturer", manufacturer, 120),
            ("model", model, 120),
            ("serial_number", serial_number, 80),
            ("location", location, 160),
            ("notes", notes, 1000),
        ):
            if value is not None:
                updates[field] = optional_text(
                    value, field=field.replace("_", " "), max_length=length
                )
        if warranty_until is not None:
            _acquired, warranty = _dates(asset["acquired_on"], warranty_until)
            updates["warranty_until"] = warranty.isoformat() if warranty else None
        if clear_warranty:
            updates["warranty_until"] = None
        if room_id is not None:
            _branch, room = _room_branch(store, asset["branch_id"], room_id)
            updates["room_id"] = room
        if clear_room:
            updates["room_id"] = None
        if storage_min_c is not None or storage_max_c is not None:
            low, high = storage_range(storage_min_c, storage_max_c)
            updates["storage_min_tenths"] = low
            updates["storage_max_tenths"] = high
        if clear_storage_range:
            updates["storage_min_tenths"] = None
            updates["storage_max_tenths"] = None
        if not updates:
            raise ValidationError("nothing to update; name at least one field")
        assignments = ", ".join(f"{field} = ?" for field in updates)
        try:
            store.connection.execute(
                f"UPDATE equipment_assets SET {assignments} WHERE id = ?",  # noqa: S608
                (*updates.values(), asset_id),
            )
        except sqlite3.IntegrityError as exc:
            raise ConflictError(
                f"an equipment asset with serial number {updates.get('serial_number')}"
                " already exists"
            ) from exc
        audit_now(store, actor, "update", "equipment_asset", asset_id, ", ".join(sorted(updates)))
    return get_equipment_asset(store, asset_id)


def _set_status(
    store: Store, actor: str, asset: EquipmentAsset, status: str, reason: str | None
) -> None:
    store.connection.execute(
        "UPDATE equipment_assets SET status = ?, status_reason = ? WHERE id = ?",
        (status, reason, asset["id"]),
    )
    audit_now(
        store, actor, "status", "equipment_asset", asset["id"], f"{asset['status']} -> {status}"
    )


def take_out_of_service(store: Store, *, actor: str, asset_id: int, reason: str) -> EquipmentAsset:
    """Take an in-service asset out of use; anyone may stop unsafe kit."""
    actor = require_actor(actor)
    clean_reason = require_text(reason, field="reason", max_length=500)
    with store.transaction():
        asset = get_equipment_asset(store, asset_id)
        if asset["status"] != "in_service":
            raise InvalidStateError(
                f"equipment asset {asset_id} is {asset['status']}, not in_service"
            )
        _set_status(store, actor, asset, "out_of_service", clean_reason)
    return get_equipment_asset(store, asset_id)


def return_to_service(store: Store, *, actor: str, asset_id: int) -> EquipmentAsset:
    """Return an asset to use, unless a failure or critical fault stands.

    A failed maintenance record is cleared only by a later passing
    record, and an open critical fault only by resolving it and then
    passing; a manual return cannot paper over either.
    """
    actor = require_actor(actor)
    with store.transaction():
        asset = get_equipment_asset(store, asset_id)
        if asset["status"] != "out_of_service":
            raise InvalidStateError(
                f"equipment asset {asset_id} is {asset['status']}, not out_of_service"
            )
        blockers = store.connection.execute(
            "SELECT (SELECT COUNT(*) FROM fault_reports WHERE asset_id = ?"
            " AND severity = 'critical' AND status != 'resolved') AS critical_faults,"
            " (SELECT result FROM maintenance_records WHERE asset_id = ?"
            " ORDER BY performed_at DESC, id DESC LIMIT 1) AS latest_result",
            (asset_id, asset_id),
        ).fetchone()
        if int(blockers["critical_faults"]):
            raise InvalidStateError(
                f"equipment asset {asset_id} has an open critical fault;"
                " resolve it and record a passing maintenance act first"
            )
        if blockers["latest_result"] == "fail":
            raise InvalidStateError(
                f"equipment asset {asset_id} last failed maintenance;"
                " record a passing maintenance act first"
            )
        _set_status(store, actor, asset, "in_service", None)
    return get_equipment_asset(store, asset_id)


def retire_equipment_asset(
    store: Store,
    *,
    actor: str,
    asset_id: int,
    reason: str,
    retired_at: str | None = None,
) -> EquipmentAsset:
    """Retire an asset for good, closing its schedules with it."""
    actor = require_actor(actor)
    clean_reason = require_text(reason, field="reason", max_length=500)
    stamp = past_instant_or_now(retired_at, field="retired at")
    with store.transaction():
        asset = get_equipment_asset(store, asset_id)
        if asset["status"] == "retired":
            raise InvalidStateError(f"equipment asset {asset_id} is already retired")
        open_faults = int(
            store.connection.execute(
                "SELECT COUNT(*) FROM fault_reports" " WHERE asset_id = ? AND status != 'resolved'",
                (asset_id,),
            ).fetchone()[0]
        )
        if open_faults:
            raise InvalidStateError(
                f"equipment asset {asset_id} has {open_faults} open fault(s);"
                " resolve them before retiring it"
            )
        closed = store.connection.execute(
            "UPDATE maintenance_schedules SET active = 0 WHERE asset_id = ? AND active = 1",
            (asset_id,),
        ).rowcount
        store.connection.execute(
            "UPDATE equipment_assets SET status = 'retired', status_reason = ?,"
            " retired_at = ? WHERE id = ?",
            (clean_reason, stamp, asset_id),
        )
        audit_now(
            store,
            actor,
            "retire",
            "equipment_asset",
            asset_id,
            f"{clean_reason}; {closed} schedule(s) closed",
        )
    return get_equipment_asset(store, asset_id)
