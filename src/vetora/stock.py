"""Stock movements: receiving, FEFO dispensing, adjustments, register.

Stock only ever changes through a movement row. Dispensing is FEFO
(first expiry, first out) and refuses expired batches; if usable stock
cannot cover the request the whole dispense refuses rather than
partially filling. Movements of controlled medicines form the
controlled-drug register.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from vetora.clinical import get_visit
from vetora.common import now_iso, row_dict
from vetora.errors import InvalidStateError, NotFoundError, StorageError, ValidationError
from vetora.inventory import get_medicine, require_witness
from vetora.registry import get_animal
from vetora.store import Store
from vetora.validation import parse_date, require_actor, require_text

MOVEMENT_KINDS = ("receive", "dispense", "adjust", "waste", "return")


def _apply_movement(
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
) -> dict[str, Any]:
    if not store.in_transaction:
        # The balance update below is read-then-write; outside BEGIN
        # IMMEDIATE another writer could interleave and lose an update.
        raise StorageError("stock movements must run inside a transaction")
    row = store.connection.execute(
        "SELECT quantity_on_hand FROM medicine_batches WHERE id = ?", (batch_id,)
    ).fetchone()
    balance = int(row[0]) + delta
    if balance < 0:
        raise InvalidStateError("movement would take stock below zero")
    store.connection.execute(
        "UPDATE medicine_batches SET quantity_on_hand = ? WHERE id = ?", (balance, batch_id)
    )
    cursor = store.connection.execute(
        "INSERT INTO stock_movements (batch_id, kind, quantity_delta, balance_after,"
        " reason, actor, witness, animal_id, visit_id, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (batch_id, kind, delta, balance, reason, actor, witness, animal_id, visit_id, now_iso()),
    )
    return {
        "movement_id": int(cursor.lastrowid or 0),
        "batch_id": batch_id,
        "kind": kind,
        "quantity_delta": delta,
        "balance_after": balance,
    }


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
        medicine = get_medicine(store, sku)
        clean_witness = require_witness(medicine, actor, witness)
        row = store.connection.execute(
            "SELECT id, expires_on FROM medicine_batches WHERE medicine_id = ? AND lot = ?",
            (medicine["id"], clean_lot),
        ).fetchone()
        if row is None:
            cursor = store.connection.execute(
                "INSERT INTO medicine_batches (medicine_id, lot, expires_on, created_at)"
                " VALUES (?, ?, ?, ?)",
                (medicine["id"], clean_lot, expiry.isoformat(), now_iso()),
            )
            batch_id = int(cursor.lastrowid or 0)
        else:
            if str(row["expires_on"]) != expiry.isoformat():
                raise ValidationError(
                    f"lot {clean_lot} already exists with expiry {row['expires_on']}"
                )
            batch_id = int(row["id"])
        movement = _apply_movement(
            store,
            batch_id=batch_id,
            kind="receive",
            delta=quantity,
            reason=clean_reason,
            actor=actor,
            witness=clean_witness,
        )
        store.audit(actor, "receive", "medicine", int(medicine["id"]), clean_lot, now_iso())
    return {"medicine": get_medicine(store, sku), "movement": movement}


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
) -> dict[str, Any]:
    """Dispense FEFO across unexpired batches, all or nothing."""
    actor = require_actor(actor)
    if quantity <= 0:
        raise ValidationError("quantity must be positive")
    clean_reason = require_text(reason, field="reason", max_length=300)
    today = parse_date(on_date, field="on date") if on_date else datetime.now(timezone.utc).date()
    with store.transaction():
        medicine = get_medicine(store, sku)
        clean_witness = require_witness(medicine, actor, witness)
        get_animal(store, animal_id)
        if visit_id is not None:
            visit = get_visit(store, visit_id)
            if visit["animal_id"] != animal_id:
                raise ValidationError("visit is for a different animal")
        batches = store.connection.execute(
            "SELECT id, lot, expires_on, quantity_on_hand FROM medicine_batches"
            " WHERE medicine_id = ? AND quantity_on_hand > 0 AND expires_on >= ?"
            " ORDER BY expires_on, id",
            (medicine["id"], today.isoformat()),
        ).fetchall()
        usable = sum(int(row["quantity_on_hand"]) for row in batches)
        if usable < quantity:
            raise InvalidStateError(
                f"only {usable} usable {medicine['unit']} of {medicine['sku']}"
                f" in stock; cannot dispense {quantity}"
            )
        remaining = quantity
        movements = []
        for row in batches:
            if remaining == 0:
                break
            take = min(remaining, int(row["quantity_on_hand"]))
            movements.append(
                {
                    **_apply_movement(
                        store,
                        batch_id=int(row["id"]),
                        kind="dispense",
                        delta=-take,
                        reason=clean_reason,
                        actor=actor,
                        witness=clean_witness,
                        animal_id=animal_id,
                        visit_id=visit_id,
                    ),
                    "lot": row["lot"],
                    "expires_on": row["expires_on"],
                }
            )
            remaining -= take
        store.audit(actor, "dispense", "medicine", int(medicine["id"]), str(quantity), now_iso())
    return {"medicine": get_medicine(store, sku), "movements": movements}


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
) -> dict[str, Any]:
    """Waste, return or correction against one named batch, with a reason."""
    actor = require_actor(actor)
    if kind not in ("adjust", "waste", "return"):
        raise ValidationError("kind must be one of adjust, waste, return")
    if delta == 0:
        raise ValidationError("delta must not be zero")
    if kind == "waste" and delta > 0:
        raise ValidationError("waste delta must be negative")
    if kind == "return" and delta < 0:
        raise ValidationError("return delta must be positive")
    clean_reason = require_text(reason, field="reason", max_length=300)
    with store.transaction():
        medicine = get_medicine(store, sku)
        clean_witness = require_witness(medicine, actor, witness)
        row = store.connection.execute(
            "SELECT id FROM medicine_batches WHERE medicine_id = ? AND lot = ?",
            (medicine["id"], require_text(lot, field="lot", max_length=64)),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"lot {lot} does not exist for {medicine['sku']}")
        movement = _apply_movement(
            store,
            batch_id=int(row["id"]),
            kind=kind,
            delta=delta,
            reason=clean_reason,
            actor=actor,
            witness=clean_witness,
        )
        store.audit(actor, kind, "medicine", int(medicine["id"]), clean_reason, now_iso())
    return {"medicine": get_medicine(store, sku), "movement": movement}


def list_batches(store: Store, *, sku: str) -> list[dict[str, Any]]:
    medicine = get_medicine(store, sku)
    rows = store.connection.execute(
        "SELECT id, medicine_id, lot, expires_on, quantity_on_hand, created_at"
        " FROM medicine_batches WHERE medicine_id = ? ORDER BY expires_on, id",
        (medicine["id"],),
    ).fetchall()
    return [row_dict(row) for row in rows]


def expiring_batches(
    store: Store, *, within_days: int, on_date: str | None = None
) -> list[dict[str, Any]]:
    if within_days < 0:
        raise ValidationError("within days must not be negative")
    today = parse_date(on_date, field="on date") if on_date else datetime.now(timezone.utc).date()
    cutoff: date = today + timedelta(days=within_days)
    rows = store.connection.execute(
        "SELECT b.id AS batch_id, m.sku, m.name, b.lot, b.expires_on, b.quantity_on_hand"
        " FROM medicine_batches b JOIN medicines m ON m.id = b.medicine_id"
        " WHERE b.quantity_on_hand > 0 AND b.expires_on <= ?"
        " ORDER BY b.expires_on, m.sku, b.id",
        (cutoff.isoformat(),),
    ).fetchall()
    return [row_dict(row) for row in rows]


def controlled_register(
    store: Store, *, sku: str | None = None, limit: int = 200
) -> list[dict[str, Any]]:
    """Every movement of controlled medicines, oldest first, with balances."""
    if limit <= 0:
        raise ValidationError("limit must be positive")
    clean_sku = require_text(sku, field="sku", max_length=64).upper() if sku else None
    rows = store.connection.execute(
        "SELECT s.id AS movement_id, m.sku, m.name, b.lot, s.kind, s.quantity_delta,"
        " s.balance_after, s.reason, s.actor, s.witness, s.animal_id, s.visit_id,"
        " s.created_at FROM stock_movements s"
        " JOIN medicine_batches b ON b.id = s.batch_id"
        " JOIN medicines m ON m.id = b.medicine_id"
        " WHERE m.controlled = 1 AND (? IS NULL OR m.sku = ?)"
        " ORDER BY s.id LIMIT ?",
        (clean_sku, clean_sku, limit),
    ).fetchall()
    return [row_dict(row) for row in rows]


def movement_history(store: Store, *, sku: str, limit: int = 200) -> list[dict[str, Any]]:
    medicine = get_medicine(store, sku)
    if limit <= 0:
        raise ValidationError("limit must be positive")
    rows = store.connection.execute(
        "SELECT s.id AS movement_id, b.lot, s.kind, s.quantity_delta, s.balance_after,"
        " s.reason, s.actor, s.witness, s.animal_id, s.visit_id, s.created_at"
        " FROM stock_movements s JOIN medicine_batches b ON b.id = s.batch_id"
        " WHERE b.medicine_id = ? ORDER BY s.id DESC LIMIT ?",
        (medicine["id"], limit),
    ).fetchall()
    return [row_dict(row) for row in rows]
