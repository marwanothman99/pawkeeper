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

from datetime import date, datetime, timezone
from typing import Any

from vetora.branches import resolve_branch
from vetora.clinical import get_visit
from vetora.common import now_iso
from vetora.controlled_signoffs import require_period_open
from vetora.errors import InvalidStateError, NotFoundError, StorageError, ValidationError
from vetora.inventory import get_medicine, require_witness
from vetora.registry import get_animal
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
) -> dict[str, Any]:
    if not store.in_transaction:
        # The balance update below is read-then-write; outside BEGIN
        # IMMEDIATE another writer could interleave and lose an update.
        raise StorageError("stock movements must run inside a transaction")
    row = store.connection.execute(
        "SELECT quantity_on_hand FROM medicine_batches WHERE id = ?", (batch_id,)
    ).fetchone()
    if row is None:
        raise NotFoundError(f"medicine batch {batch_id} does not exist")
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


def fefo_batches(store: Store, *, medicine_id: int, branch_id: int, today: date) -> list[Any]:
    """Unexpired batches with stock at a branch, earliest expiry first."""
    return store.connection.execute(
        "SELECT id, lot, expires_on, quantity_on_hand FROM medicine_batches"
        " WHERE medicine_id = ? AND branch_id = ? AND quantity_on_hand > 0"
        " AND expires_on >= ? ORDER BY expires_on, id",
        (medicine_id, branch_id, today.isoformat()),
    ).fetchall()


def fefo_allocations(batches: list[Any], quantity: int) -> list[tuple[Any, int]]:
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


def _site_medicine_witness(
    store: Store, branch: str | int | None, sku: str, actor: str, witness: str | None
) -> tuple[dict[str, Any], dict[str, Any], str | None]:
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
) -> dict[str, Any]:
    actor = require_actor(actor)
    clean_lot = require_text(lot, field="lot", max_length=64)
    expiry = parse_date(expires_on, field="expires on")
    if expiry < datetime.now(timezone.utc).date():
        raise ValidationError("cannot receive stock that is already expired")
    if quantity <= 0:
        raise ValidationError("quantity must be positive")
    clean_reason = require_text(reason, field="reason", max_length=300)
    with store.transaction():
        site, medicine, clean_witness = _site_medicine_witness(store, branch, sku, actor, witness)
        row = store.connection.execute(
            "SELECT id, expires_on FROM medicine_batches"
            " WHERE medicine_id = ? AND branch_id = ? AND lot = ?",
            (medicine["id"], site["id"], clean_lot),
        ).fetchone()
        if row is None:
            cursor = store.connection.execute(
                "INSERT INTO medicine_batches"
                " (medicine_id, branch_id, lot, expires_on, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (medicine["id"], site["id"], clean_lot, expiry.isoformat(), now_iso()),
            )
            batch_id = int(cursor.lastrowid or 0)
        else:
            if str(row["expires_on"]) != expiry.isoformat():
                raise ValidationError(
                    f"lot {clean_lot} already exists with expiry {row['expires_on']}"
                )
            batch_id = int(row["id"])
        movement = apply_movement(
            store,
            batch_id=batch_id,
            kind="receive",
            delta=quantity,
            reason=clean_reason,
            actor=actor,
            witness=clean_witness,
        )
        store.audit(
            actor,
            "receive",
            "medicine",
            int(medicine["id"]),
            f"{site['code']} {clean_lot}",
            now_iso(),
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
) -> dict[str, Any]:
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
            visit = get_visit(store, visit_id)
            if visit["animal_id"] != animal_id:
                raise ValidationError("visit is for a different animal")
            visit_branch_id = _visit_branch_id(store, visit_id)
        if branch is not None:
            site = resolve_branch(store, branch, require_active=True)
            if visit_branch_id is not None and int(site["id"]) != visit_branch_id:
                visit_site = resolve_branch(store, visit_branch_id)
                raise ValidationError(
                    f"visit {visit_id} was at branch {visit_site['code']},"
                    f" not {site['code']}; dispense from the visit's branch"
                )
        elif visit_branch_id is not None:
            site = resolve_branch(store, visit_branch_id, require_active=True)
        else:
            site = resolve_branch(store, None, require_active=True)
        batches = fefo_batches(
            store, medicine_id=int(medicine["id"]), branch_id=int(site["id"]), today=today
        )
        usable = sum(int(row["quantity_on_hand"]) for row in batches)
        if usable < quantity:
            raise InvalidStateError(
                f"only {usable} usable {medicine['unit']} of {medicine['sku']}"
                f" in stock at branch {site['code']}; cannot dispense {quantity}"
            )
        movements = [
            {
                **apply_movement(
                    store,
                    batch_id=int(row["id"]),
                    kind="dispense",
                    delta=-take,
                    reason=clean_reason,
                    actor=actor,
                    witness=clean_witness,
                    animal_id=animal_id,
                    visit_id=visit_id,
                    surgery_case_id=surgery_case_id,
                ),
                "lot": row["lot"],
                "expires_on": row["expires_on"],
            }
            for row, take in fefo_allocations(batches, quantity)
        ]
        store.audit(
            actor,
            "dispense",
            "medicine",
            int(medicine["id"]),
            f"{site['code']} {quantity}",
            now_iso(),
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
) -> dict[str, Any]:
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
        row = store.connection.execute(
            "SELECT id FROM medicine_batches"
            " WHERE medicine_id = ? AND branch_id = ? AND lot = ?",
            (medicine["id"], site["id"], require_text(lot, field="lot", max_length=64)),
        ).fetchone()
        if row is None:
            raise NotFoundError(
                f"lot {lot} does not exist for {medicine['sku']} at branch {site['code']}"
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
        store.audit(
            actor,
            kind,
            "medicine",
            int(medicine["id"]),
            f"{site['code']} {clean_reason}",
            now_iso(),
        )
    return _stock_result(store, sku, site, movement=movement)


def _stock_result(
    store: Store,
    sku: str,
    site: dict[str, Any],
    *,
    movement: dict[str, Any] | None = None,
    movements: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The shared stock-command answer: branch, branch-scoped totals,
    and the movement(s) that changed them."""
    result: dict[str, Any] = {
        "branch_code": site["code"],
        "medicine": get_medicine(store, sku, branch=int(site["id"])),
    }
    if movement is not None:
        result["movement"] = movement
    if movements is not None:
        result["movements"] = movements
    return result
