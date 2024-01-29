"""Controlled-drug discrepancy investigations and reconciliation sign-offs.

A variance - from a stock count, a sign-off, or a manual report -
opens an investigation with a notes timeline. It moves
open -> investigating -> resolved or escalated (an escalated case can
be picked up again); resolution requires a manager different from the
investigator, enforced here as segregation of duties and by role at
the CLI boundary. A periodic sign-off records counted versus book
quantity for one branch and medicine, signed by two distinct people;
once signed, controlled movements dated on or before the period end
are refused, so a closed period cannot quietly change underneath
the signature.
"""

from __future__ import annotations

from typing import Any

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import now_iso, row_dict
from vetora.controlled_audit import require_controlled_medicine
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.store import Store
from vetora.validation import (
    require_actor,
    require_choice,
    require_positive_id,
    require_text,
)

INVESTIGATION_STATUSES = ("open", "investigating", "resolved", "escalated")

_CASE_SELECT = (
    "SELECT i.id, i.branch_id, br.code AS branch_code, i.medicine_id, m.sku,"
    " m.name, m.unit, i.source, i.stock_count_id, i.signoff_id,"
    " i.variance_units, i.status, i.opened_by, i.investigator,"
    " i.resolved_by, i.resolution, i.created_at, i.updated_at, i.resolved_at"
    " FROM controlled_investigations i"
    " JOIN branches br ON br.id = i.branch_id"
    " JOIN medicines m ON m.id = i.medicine_id"
)


def insert_investigation(
    store: Store,
    *,
    branch_id: int,
    medicine_id: int,
    source: str,
    variance_units: int,
    opened_by: str,
    stock_count_id: int | None = None,
    signoff_id: int | None = None,
) -> int:
    cursor = store.connection.execute(
        "INSERT INTO controlled_investigations (branch_id, medicine_id, source,"
        " stock_count_id, signoff_id, variance_units, status, opened_by,"
        " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?, ?)",
        (
            branch_id,
            medicine_id,
            source,
            stock_count_id,
            signoff_id,
            variance_units,
            opened_by,
            now_iso(),
            now_iso(),
        ),
    )
    return int(cursor.lastrowid or 0)


def add_note_row(store: Store, investigation_id: int, author: str, note: str) -> None:
    store.connection.execute(
        "INSERT INTO controlled_investigation_notes"
        " (investigation_id, author, note, created_at) VALUES (?, ?, ?, ?)",
        (investigation_id, author, note, now_iso()),
    )


def open_investigation(
    store: Store,
    *,
    actor: str,
    sku: str,
    note: str,
    variance_units: int | None = None,
    branch: str | int | None = None,
    stock_count_id: int | None = None,
) -> dict[str, Any]:
    """Open a discrepancy case manually or from a stock-count variance.

    From a count, the branch and variance are read from the count's
    lines for the medicine (counted minus expected, summed in SQL),
    never retyped; a zero or uncounted variance refuses.
    """
    actor = require_actor(actor)
    clean_note = require_text(note, field="note", max_length=1000)
    with store.transaction():
        medicine = require_controlled_medicine(store, sku)
        if stock_count_id is not None:
            require_positive_id(stock_count_id, field="stock count id")
            row = store.connection.execute(
                "SELECT c.branch_id, COUNT(l.id) AS lines,"
                " COALESCE(SUM(l.counted_quantity - l.expected_quantity), 0)"
                "   AS variance_units,"
                " COALESCE(SUM(CASE WHEN l.counted_quantity IS NULL"
                "              THEN 1 ELSE 0 END), 0) AS uncounted"
                " FROM stock_counts c"
                " LEFT JOIN stock_count_lines l ON l.count_id = c.id"
                "   AND l.batch_id IN (SELECT id FROM medicine_batches"
                "                      WHERE medicine_id = ?)"
                " WHERE c.id = ? GROUP BY c.id",
                (medicine["id"], stock_count_id),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"stock count {stock_count_id} does not exist")
            if int(row["lines"]) == 0 or int(row["uncounted"]) > 0:
                raise InvalidStateError(
                    f"stock count {stock_count_id} has no counted lines for" f" {medicine['sku']}"
                )
            variance = int(row["variance_units"])
            if variance == 0:
                raise InvalidStateError(
                    f"stock count {stock_count_id} shows no variance for"
                    f" {medicine['sku']}; nothing to investigate"
                )
            if variance_units is not None and variance_units != variance:
                raise ValidationError(
                    "variance units disagree with the stock count; omit it"
                    " to use the counted variance"
                )
            branch_id = int(row["branch_id"])
            source = "stock_count"
        else:
            if variance_units is None or variance_units == 0:
                raise ValidationError("variance units must be a non-zero integer")
            variance = variance_units
            branch_id = int(resolve_branch(store, branch, require_active=True)["id"])
            source = "manual"
        case_id = insert_investigation(
            store,
            branch_id=branch_id,
            medicine_id=int(medicine["id"]),
            source=source,
            variance_units=variance,
            opened_by=actor,
            stock_count_id=stock_count_id,
        )
        add_note_row(store, case_id, actor, clean_note)
        store.audit(
            actor,
            "open",
            "controlled_investigation",
            case_id,
            f"{medicine['sku']} {variance:+d}",
            now_iso(),
        )
    return get_investigation(store, case_id)


def get_investigation(store: Store, investigation_id: int) -> dict[str, Any]:
    require_positive_id(investigation_id, field="investigation id")
    row = store.connection.execute(_CASE_SELECT + " WHERE i.id = ?", (investigation_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"controlled investigation {investigation_id} does not exist")
    case = row_dict(row)
    notes = store.connection.execute(
        "SELECT id, author, note, created_at FROM controlled_investigation_notes"
        " WHERE investigation_id = ? ORDER BY id",
        (investigation_id,),
    ).fetchall()
    case["notes"] = [row_dict(note) for note in notes]
    return case


def list_investigations(
    store: Store,
    *,
    status: str | None = None,
    branch: str | int | None = None,
    sku: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    require_choice(status, INVESTIGATION_STATUSES, field="status", include_value=False)
    if limit <= 0:
        raise ValidationError("limit must be positive")
    branch_id = branch_filter_id(store, branch)
    clean_sku = str(require_controlled_medicine(store, sku)["sku"]) if sku else None
    rows = store.connection.execute(
        _CASE_SELECT + " WHERE (? IS NULL OR i.status = ?) AND (? IS NULL OR i.branch_id = ?)"
        " AND (? IS NULL OR m.sku = ?) ORDER BY i.id DESC LIMIT ?",
        (status, status, branch_id, branch_id, clean_sku, clean_sku, limit),
    ).fetchall()
    return [row_dict(row) for row in rows]


def _transition(
    store: Store,
    *,
    actor: str,
    investigation_id: int,
    allowed: tuple[str, ...],
    update_sql: str,
    params: tuple[Any, ...],
    note: str | None,
    audit_action: str,
) -> dict[str, Any]:
    actor = require_actor(actor)
    with store.transaction():
        case = get_investigation(store, investigation_id)
        if case["status"] not in allowed:
            raise InvalidStateError(
                f"investigation {investigation_id} is {case['status']};"
                f" this step needs {' or '.join(allowed)}"
            )
        store.connection.execute(update_sql, (*params, now_iso(), investigation_id))
        if note is not None:
            add_note_row(store, investigation_id, actor, note)
        store.audit(
            actor,
            audit_action,
            "controlled_investigation",
            investigation_id,
            str(case["sku"]),
            now_iso(),
        )
    return get_investigation(store, investigation_id)


def start_investigation(store: Store, *, actor: str, investigation_id: int) -> dict[str, Any]:
    """Pick a case up: open or escalated -> investigating, naming the investigator."""
    return _transition(
        store,
        actor=actor,
        investigation_id=investigation_id,
        allowed=("open", "escalated"),
        update_sql="UPDATE controlled_investigations SET status = 'investigating',"
        " investigator = ?, updated_at = ? WHERE id = ?",
        params=(require_actor(actor),),
        note=None,
        audit_action="investigate",
    )


def add_investigation_note(
    store: Store, *, actor: str, investigation_id: int, note: str
) -> dict[str, Any]:
    clean_note = require_text(note, field="note", max_length=1000)
    return _transition(
        store,
        actor=actor,
        investigation_id=investigation_id,
        allowed=("open", "investigating", "escalated"),
        update_sql="UPDATE controlled_investigations SET updated_at = ? WHERE id = ?",
        params=(),
        note=clean_note,
        audit_action="note",
    )


def escalate_investigation(
    store: Store, *, actor: str, investigation_id: int, reason: str
) -> dict[str, Any]:
    clean_reason = require_text(reason, field="reason", max_length=1000)
    return _transition(
        store,
        actor=actor,
        investigation_id=investigation_id,
        allowed=("open", "investigating"),
        update_sql="UPDATE controlled_investigations SET status = 'escalated',"
        " updated_at = ? WHERE id = ?",
        params=(),
        note=f"Escalated: {clean_reason}",
        audit_action="escalate",
    )


def resolve_investigation(
    store: Store, *, actor: str, investigation_id: int, resolution: str
) -> dict[str, Any]:
    """Resolve an investigated case; the resolver differs from the investigator."""
    actor = require_actor(actor)
    clean_resolution = require_text(resolution, field="resolution", max_length=1000)
    with store.transaction():
        case = get_investigation(store, investigation_id)
        if case["status"] != "investigating":
            raise InvalidStateError(
                f"investigation {investigation_id} is {case['status']};"
                " only an investigating case can be resolved"
            )
        if case["investigator"] == actor:
            raise InvalidStateError(
                "the investigator cannot resolve their own investigation;"
                " a different manager must sign the resolution"
            )
        store.connection.execute(
            "UPDATE controlled_investigations SET status = 'resolved',"
            " resolved_by = ?, resolution = ?, resolved_at = ?, updated_at = ?"
            " WHERE id = ?",
            (actor, clean_resolution, now_iso(), now_iso(), investigation_id),
        )
        add_note_row(store, investigation_id, actor, f"Resolved: {clean_resolution}")
        store.audit(
            actor,
            "resolve",
            "controlled_investigation",
            investigation_id,
            str(case["sku"]),
            now_iso(),
        )
    return get_investigation(store, investigation_id)
