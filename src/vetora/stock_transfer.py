"""Moving stock between branches.

A transfer draws FEFO from the source branch's unexpired batches and
lands in batches of the same lot and expiry at the destination, so
expiry discipline survives the move. Both sides write a movement row
(``transfer_out`` / ``transfer_in``) and an audit entry, inside one
transaction: a failure part-way leaves neither side changed. Expired
stock never transfers, and controlled medicines need a witness
different from the actor, exactly as for any other movement.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from vetora.branches import resolve_branch
from vetora.common import now_iso
from vetora.errors import InvalidStateError, ValidationError
from vetora.inventory import get_medicine, require_witness
from vetora.stock import apply_movement
from vetora.store import Store
from vetora.validation import parse_date, require_actor, require_text


def transfer_stock(
    store: Store,
    *,
    actor: str,
    sku: str,
    quantity: int,
    from_branch: str | int,
    to_branch: str | int,
    reason: str = "branch transfer",
    witness: str | None = None,
    on_date: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    if quantity <= 0:
        raise ValidationError("quantity must be positive")
    clean_reason = require_text(reason, field="reason", max_length=300)
    today = parse_date(on_date, field="on date") if on_date else datetime.now(timezone.utc).date()
    with store.transaction():
        source = resolve_branch(store, from_branch, require_active=True)
        destination = resolve_branch(store, to_branch, require_active=True)
        if source["id"] == destination["id"]:
            raise ValidationError(
                f"source and destination are both branch {source['code']};"
                " a transfer must move stock between branches"
            )
        medicine = get_medicine(store, sku)
        clean_witness = require_witness(medicine, actor, witness)
        batches = store.connection.execute(
            "SELECT id, lot, expires_on, quantity_on_hand FROM medicine_batches"
            " WHERE medicine_id = ? AND branch_id = ? AND quantity_on_hand > 0"
            " AND expires_on >= ? ORDER BY expires_on, id",
            (medicine["id"], source["id"], today.isoformat()),
        ).fetchall()
        usable = sum(int(row["quantity_on_hand"]) for row in batches)
        if usable < quantity:
            raise InvalidStateError(
                f"only {usable} usable {medicine['unit']} of {medicine['sku']}"
                f" at branch {source['code']}; cannot transfer {quantity}"
                " (expired stock never transfers)"
            )
        detail = f"{clean_reason} ({source['code']} -> {destination['code']})"
        remaining = quantity
        movements = []
        for row in batches:
            if remaining == 0:
                break
            take = min(remaining, int(row["quantity_on_hand"]))
            destination_batch_id = _destination_batch(
                store,
                medicine_id=int(medicine["id"]),
                branch_id=int(destination["id"]),
                lot=str(row["lot"]),
                expires_on=str(row["expires_on"]),
            )
            out = apply_movement(
                store,
                batch_id=int(row["id"]),
                kind="transfer_out",
                delta=-take,
                reason=detail,
                actor=actor,
                witness=clean_witness,
            )
            into = apply_movement(
                store,
                batch_id=destination_batch_id,
                kind="transfer_in",
                delta=take,
                reason=detail,
                actor=actor,
                witness=clean_witness,
            )
            movements.append(
                {
                    "lot": row["lot"],
                    "expires_on": row["expires_on"],
                    "quantity": take,
                    "from_balance_after": out["balance_after"],
                    "to_balance_after": into["balance_after"],
                }
            )
            remaining -= take
        summary = f"{medicine['sku']} {quantity} {source['code']} -> {destination['code']}"
        store.audit(actor, "transfer_out", "branch", int(source["id"]), summary, now_iso())
        store.audit(actor, "transfer_in", "branch", int(destination["id"]), summary, now_iso())
    return {
        "sku": medicine["sku"],
        "quantity": quantity,
        "from_branch": source["code"],
        "to_branch": destination["code"],
        "movements": movements,
    }


def _destination_batch(
    store: Store, *, medicine_id: int, branch_id: int, lot: str, expires_on: str
) -> int:
    """The destination batch for a lot, created empty if this is its
    first arrival at the branch. A lot already held there with a
    different expiry refuses: one lot, one expiry, everywhere."""
    row = store.connection.execute(
        "SELECT id, expires_on FROM medicine_batches"
        " WHERE medicine_id = ? AND branch_id = ? AND lot = ?",
        (medicine_id, branch_id, lot),
    ).fetchone()
    if row is not None:
        if str(row["expires_on"]) != expires_on:
            raise ValidationError(
                f"lot {lot} already exists at the destination with expiry"
                f" {row['expires_on']}, not {expires_on}"
            )
        return int(row["id"])
    cursor = store.connection.execute(
        "INSERT INTO medicine_batches (medicine_id, branch_id, lot, expires_on, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (medicine_id, branch_id, lot, expires_on, now_iso()),
    )
    return int(cursor.lastrowid or 0)
