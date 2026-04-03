"""Equipment status moves: out of service, back, and retired.

Anyone may take unsafe kit out of service; returning it is the
guarded direction. A failed maintenance record is cleared only by
a later passing record, and an open critical fault only by
resolving it and then passing, so a manual return cannot paper
over either. Retiring is final, refuses while faults are open, and
deactivates the asset's schedules in the same transaction so a
retired asset accrues no overdue work.
"""

from __future__ import annotations

from vetora.common import audit_now
from vetora.equipment import get_equipment_asset
from vetora.errors import InvalidStateError
from vetora.results_equipment import EquipmentAsset
from vetora.store import Store
from vetora.validation import past_instant_or_now, require_actor, require_text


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
