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

from pawkeeper.branches import resolve_branch
from pawkeeper.common import (
    audit_now,
)
from pawkeeper.errors import InvalidStateError, ValidationError
from pawkeeper.inventory import ensure_batch, get_medicine, require_witness
from pawkeeper.results_inventory import StockTransferResult, TransferMovement
from pawkeeper.stock import apply_movement, clean_stock_request, fefo_allocations, fefo_batches
from pawkeeper.store import Store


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
) -> StockTransferResult:
    actor, clean_reason, today = clean_stock_request(actor, quantity, reason, on_date)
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
        batches = fefo_batches(
            store, medicine_id=medicine["id"], branch_id=source["id"], today=today
        )
        usable = sum(int(row["quantity_on_hand"]) for row in batches)
        if usable < quantity:
            raise InvalidStateError(
                f"only {usable} usable {medicine['unit']} of {medicine['sku']}"
                f" at branch {source['code']}; cannot transfer {quantity}"
                " (expired stock never transfers)"
            )
        detail = f"{clean_reason} ({source['code']} -> {destination['code']})"
        movements: list[TransferMovement] = []
        for row, take in fefo_allocations(batches, quantity):
            destination_batch_id = ensure_batch(
                store,
                medicine_id=medicine["id"],
                branch_id=destination["id"],
                lot=str(row["lot"]),
                expires_on=str(row["expires_on"]),
                where=" at the destination",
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
        summary = f"{medicine['sku']} {quantity} {source['code']} -> {destination['code']}"
        audit_now(store, actor, "transfer_out", "branch", source["id"], summary)
        audit_now(store, actor, "transfer_in", "branch", destination["id"], summary)
    return {
        "sku": medicine["sku"],
        "quantity": quantity,
        "from_branch": source["code"],
        "to_branch": destination["code"],
        "movements": movements,
    }
