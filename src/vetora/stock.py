"""Stock movements: receiving, FEFO dispensing, adjustments, register.

Stock only ever changes through a movement row. Dispensing is FEFO
(first expiry, first out) and refuses expired batches; if usable stock
cannot cover the request the whole dispense refuses rather than
partially filling. Movements of controlled medicines form the
controlled-drug register. Batches belong to a branch and every stock
command is branch-scoped: dispensing draws only from the named branch,
or the branch of the visit it is tied to, or the main branch.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timezone

from vetora.branches import resolve_branch
from vetora.clinical import get_visit
from vetora.common import audit_now, fetch_row, mutation, now_iso
from vetora.common_guards import require_same_animal
from vetora.controlled_signoffs import require_period_open
from vetora.errors import InvalidStateError, NotFoundError, StorageError, ValidationError
from vetora.inventory import ensure_batch, get_medicine, require_witness
from vetora.registry import get_animal
from vetora.results_branches import Branch
from vetora.results_inventory import (
    DispensedMovement,
    Medicine,
    StockCommandResult,
    StockMovement,
)
from vetora.store import Store
from vetora.validation import parse_date, require_actor, require_choice, require_text

MOVEMENT_KINDS = ("receive", "dispense", "adjust", "waste", "return", "transfer_out", "transfer_in")


def apply_movement(
    store: Store,
    *,
    batch_id: int,
    kind: str,
    delta: int,
    reason: str,
    actor: str,
    witness: str | None,
    animal_id: int | None = None,
    visit_id: int | None = None,
    surgery_case_id: int | None = None,
) -> StockMovement:
    if not store.in_transaction:
        # The balance update below is read-then-write; outside BEGIN
        # IMMEDIATE another writer could interleave and lose an update.
        raise StorageError("stock movements must run inside a transaction")
    row = fetch_row(
        store,
        "SELECT quantity_on_hand FROM medicine_batches WHERE id = ?",
        (batch_id,),
        missing=f"medicine batch {batch_id} does not exist",
    )
    require_period_open(store, batch_id)
    balance = int(row[0]) + delta
    if balance < 0:
        raise InvalidStateError("movement would take stock below zero")
    store.connection.execute(
        "UPDATE medicine_batches SET quantity_on_hand = ? WHERE id = ?", (balance, batch_id)
    )
    cursor = store.connection.execute(
        "INSERT INTO stock_movements (batch_id, kind, quantity_delta, balance_after,"
        " reason, actor, witness, animal_id, visit_id, surgery_case_id, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            batch_id,
            kind,
            delta,
            balance,
            reason,
            actor,
            witness,
            animal_id,
            visit_id,
            surgery_case_id,
            now_iso(),
        ),
    )
    return {
        "movement_id": int(cursor.lastrowid or 0),
        "batch_id": batch_id,
        "kind": kind,
        "quantity_delta": delta,
        "balance_after": balance,
    }


def clean_stock_request(
    actor: str, quantity: int, reason: str, on_date: str | None
) -> tuple[str, str, date]:
    """Shared dispense/transfer preamble: actor, quantity, reason, day."""
    actor = require_actor(actor)
    if quantity <= 0:
        raise ValidationError("quantity must be positive")
    clean_reason = require_text(reason, field="reason", max_length=300)
    today = parse_date(on_date, field="on date") if on_date else datetime.now(timezone.utc).date()
    return actor, clean_reason, today


def fefo_batches(
    store: Store, *, medicine_id: int, branch_id: int, today: date
) -> list[sqlite3.Row]:
    """Unexpired batches with stock at a branch, earliest expiry first."""
    return store.connection.execute(
        "SELECT id, lot, expires_on, quantity_on_hand FROM medicine_batches"
        " WHERE medicine_id = ? AND branch_id = ? AND quantity_on_hand > 0"
        " AND expires_on >= ? ORDER BY expires_on, id",
        (medicine_id, branch_id, today.isoformat()),
    ).fetchall()


def fefo_allocations(batches: list[sqlite3.Row], quantity: int) -> list[tuple[sqlite3.Row, int]]:
    """Split ``quantity`` across FEFO batches; caller checked it fits."""
    allocations = []
    remaining = quantity
    for row in batches:
        if remaining == 0:
            break
        take = min(remaining, int(row["quantity_on_hand"]))
        allocations.append((row, take))
        remaining -= take
    return allocations


def dispense_fefo(
    store: Store,
    *,
    medicine: Medicine,
    site: Branch,
    quantity: int,
    today: date,
    actor: str,
    witness: str | None,
    animal_id: int,
    reason: str,
    visit_id: int | None = None,
    surgery_case_id: int | None = None,
) -> list[DispensedMovement]:
    """Draw ``quantity`` FEFO from one branch inside the caller's transaction.

    The one stock-decrement path for dispensing: manual dispensing and
    pharmacy dispensing against a prescription both land here, so the
    expired-batch refusal, the all-or-nothing usable-stock check, the
    controlled witness already validated by the caller and the
    closed-period guard inside ``apply_movement`` cannot drift between
    them. The caller owns the transaction and any record the movements
    belong to, so the decrement and that record commit together.
    """
    batches = fefo_batches(store, medicine_id=medicine["id"], branch_id=site["id"], today=today)
    usable = sum(int(row["quantity_on_hand"]) for row in batches)
    if usable < quantity:
        raise InvalidStateError(
            f"only {usable} usable {medicine['unit']} of {medicine['sku']}"
            f" in stock at branch {site['code']}; cannot dispense {quantity}"
        )
    return [
        {
            **apply_movement(
                store,
                batch_id=int(row["id"]),
                kind="dispense",
                delta=-take,
                reason=reason,
                actor=actor,
                witness=witness,
                animal_id=animal_id,
                visit_id=visit_id,
                surgery_case_id=surgery_case_id,
            ),
            "lot": row["lot"],
            "expires_on": row["expires_on"],
        }
        for row, take in fefo_allocations(batches, quantity)
    ]


def _site_medicine_witness(
    store: Store, branch: str | int | None, sku: str, actor: str, witness: str | None
) -> tuple[Branch, Medicine, str | None]:
    """Active branch, medicine and validated witness for a stock write."""
    site = resolve_branch(store, branch, require_active=True)
    medicine = get_medicine(store, sku)
    return site, medicine, require_witness(medicine, actor, witness)


def receive_stock(
    store: Store,
    *,
    actor: str,
    sku: str,
    lot: str,
    expires_on: str,
    quantity: int,
    reason: str = "delivery",
    witness: str | None = None,
    branch: str | int | None = None,
) -> StockCommandResult:
    with mutation(store, actor) as actor:
        clean_lot = require_text(lot, field="lot", max_length=64)
        expiry = parse_date(expires_on, field="expires on")
        if expiry < datetime.now(timezone.utc).date():
            raise ValidationError("cannot receive stock that is already expired")
        if quantity <= 0:
            raise ValidationError("quantity must be positive")
        clean_reason = require_text(reason, field="reason", max_length=300)
        site, medicine, clean_witness = _site_medicine_witness(store, branch, sku, actor, witness)
        batch_id = ensure_batch(store, medicine["id"], site["id"], clean_lot, expiry.isoformat())
        movement = apply_movement(
            store,
            batch_id=batch_id,
            kind="receive",
            delta=quantity,
            reason=clean_reason,
            actor=actor,
            witness=clean_witness,
        )
        audit_now(
            store, actor, "receive", "medicine", int(medicine["id"]), f"{site['code']} {clean_lot}"
        )
    return _stock_result(store, sku, site, movement=movement)


def dispense(
    store: Store,
    *,
    actor: str,
    sku: str,
    quantity: int,
    animal_id: int,
    visit_id: int | None = None,
    reason: str = "treatment",
    witness: str | None = None,
    on_date: str | None = None,
    branch: str | int | None = None,
    surgery_case_id: int | None = None,
) -> StockCommandResult:
    """Dispense FEFO across unexpired batches at one branch, all or nothing.

    The branch is the explicit ``branch`` if given, else the branch of
    the visit (its appointment's room, or the veterinarian's home
    branch for a walk-in visit), else the main branch. An explicit
    branch that contradicts the visit refuses rather than silently
    drawing stock from a different site than the animal was seen at.
    """
    actor, clean_reason, today = clean_stock_request(actor, quantity, reason, on_date)
    with store.transaction():
        medicine = get_medicine(store, sku)
        clean_witness = require_witness(medicine, actor, witness)
        get_animal(store, animal_id)
        visit_branch_id: int | None = None
        if visit_id is not None:
            require_same_animal(get_visit(store, visit_id), animal_id, label="visit")
            visit_branch_id = _visit_branch_id(store, visit_id)
        if branch is not None:
            site = resolve_branch(store, branch, require_active=True)
            if visit_branch_id is not None and site["id"] != visit_branch_id:
                visit_site = resolve_branch(store, visit_branch_id)
                raise ValidationError(
                    f"visit {visit_id} was at branch {visit_site['code']},"
                    f" not {site['code']}; dispense from the visit's branch"
                )
        elif visit_branch_id is not None:
            site = resolve_branch(store, visit_branch_id, require_active=True)
        else:
            site = resolve_branch(store, None, require_active=True)
        movements = dispense_fefo(
            store,
            medicine=medicine,
            site=site,
            quantity=quantity,
            today=today,
            actor=actor,
            witness=clean_witness,
            animal_id=animal_id,
            reason=clean_reason,
            visit_id=visit_id,
            surgery_case_id=surgery_case_id,
        )
        audit_now(
            store, actor, "dispense", "medicine", int(medicine["id"]), f"{site['code']} {quantity}"
        )
    return _stock_result(store, sku, site, movements=movements)


def _visit_branch_id(store: Store, visit_id: int) -> int:
    """Where a visit happened: its appointment's room branch, else the
    veterinarian's home branch for a walk-in visit."""
    row = store.connection.execute(
        "SELECT COALESCE(r.branch_id, s.branch_id) AS branch_id FROM visits v"
        " JOIN staff s ON s.id = v.veterinarian_id"
        " LEFT JOIN appointments ap ON ap.id = v.appointment_id"
        " LEFT JOIN rooms r ON r.id = ap.room_id WHERE v.id = ?",
        (visit_id,),
    ).fetchone()
    if row is None or row[0] is None:
        # Callers validate the visit first, but a deleted visit or a
        # veterinarian without a home branch must fail typed, not crash.
        raise NotFoundError(f"visit {visit_id} does not exist or has no branch")
    return int(row[0])


def adjust_stock(
    store: Store,
    *,
    actor: str,
    sku: str,
    lot: str,
    delta: int,
    kind: str,
    reason: str,
    witness: str | None = None,
    branch: str | int | None = None,
) -> StockCommandResult:
    """Waste, return or correction against one named batch, with a reason."""
    actor = require_actor(actor)
    require_choice(kind, ("adjust", "waste", "return"), field="kind", include_value=False)
    if delta == 0:
        raise ValidationError("delta must not be zero")
    if kind == "waste" and delta > 0:
        raise ValidationError("waste delta must be negative")
    if kind == "return" and delta < 0:
        raise ValidationError("return delta must be positive")
    clean_reason = require_text(reason, field="reason", max_length=300)
    with store.transaction():
        site, medicine, clean_witness = _site_medicine_witness(store, branch, sku, actor, witness)
        row = fetch_row(
            store,
            "SELECT id FROM medicine_batches"
            " WHERE medicine_id = ? AND branch_id = ? AND lot = ?",
            (medicine["id"], site["id"], require_text(lot, field="lot", max_length=64)),
            missing=f"lot {lot} does not exist for {medicine['sku']} at branch {site['code']}",
        )
        movement = apply_movement(
            store,
            batch_id=int(row["id"]),
            kind=kind,
            delta=delta,
            reason=clean_reason,
            actor=actor,
            witness=clean_witness,
        )
        audit_now(
            store, actor, kind, "medicine", int(medicine["id"]), f"{site['code']} {clean_reason}"
        )
    return _stock_result(store, sku, site, movement=movement)


def _stock_result(
    store: Store,
    sku: str,
    site: Branch,
    *,
    movement: StockMovement | None = None,
    movements: list[DispensedMovement] | None = None,
) -> StockCommandResult:
    """The shared stock-command answer: branch, branch-scoped totals,
    and the movement(s) that changed them."""
    result: StockCommandResult = {
        "branch_code": site["code"],
        "medicine": get_medicine(store, sku, branch=site["id"]),
    }
    if movement is not None:
        result["movement"] = movement
    if movements is not None:
        result["movements"] = movements
    return result
