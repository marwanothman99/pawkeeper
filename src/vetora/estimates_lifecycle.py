"""Estimate lifecycle: send, consent, accept, decline, revise, convert.

The state machine is ``draft -> sent -> accepted | declined``, with
``expired`` derived from a sent estimate past its validity and
``superseded`` reached by revising a draft or sent estimate into a
new draft. Acceptance needs a recorded client consent and must land
on or before ``valid_until``; declining needs a reason. Conversion
creates the draft invoice through the billing creation path - same
owner derivation, discount, tax rate and line pricing - in the same
transaction, so an accepted estimate and its invoice can never
half-exist. Deposit money is recorded against the estimate itself,
capped at the deposit due the totals view derives.
"""

from __future__ import annotations

from vetora.common import insert_audited, now_iso, require_transition
from vetora.errors import InvalidStateError, ValidationError
from vetora.estimates import get_estimate
from vetora.estimates_lines import estimate_consent
from vetora.results_estimates import Estimate
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_date,
    past_instant_or_now,
    require_actor,
    require_text,
    utc_today,
)

TRANSITIONS: dict[str, tuple[str, ...]] = {
    "draft": ("sent", "superseded"),
    "sent": ("accepted", "declined", "superseded"),
    "accepted": (),
    "declined": (),
    "superseded": (),
}


def _move(
    store: Store,
    *,
    actor: str,
    estimate: Estimate,
    new_status: str,
    update_sql: str,
    update_params: tuple[object, ...],
    detail: str,
) -> None:
    require_transition(TRANSITIONS, f"estimate {estimate['id']}", estimate["status"], new_status)
    store.connection.execute(update_sql, update_params)
    store.audit(
        actor,
        "status",
        "estimate",
        estimate["id"],
        f"{estimate['status']} -> {new_status}: {detail}",
        now_iso(),
    )


def send_estimate(
    store: Store, *, actor: str, estimate_id: int, sent_at: str | None = None
) -> Estimate:
    actor = require_actor(actor)
    stamp = past_instant_or_now(sent_at, field="sent at")
    with store.transaction():
        estimate = get_estimate(store, estimate_id)
        if stamp[:10] > estimate["valid_until"]:
            raise ValidationError(
                f"estimate {estimate_id} was only valid until {estimate['valid_until']};"
                " extend its validity before sending"
            )
        if estimate["line_count"] == 0:
            raise InvalidStateError(f"estimate {estimate_id} has no lines to send")
        if estimate["discount_cents"] > estimate["subtotal_cents"]:
            raise ValidationError("discount must not exceed the subtotal")
        if estimate["deposit_due_cents"] > estimate["total_cents"]:
            raise ValidationError("deposit due must not exceed the estimate total")
        _move(
            store,
            actor=actor,
            estimate=estimate,
            new_status="sent",
            update_sql="UPDATE estimates SET status = 'sent', sent_at = ? WHERE id = ?",
            update_params=(stamp, estimate_id),
            detail=f"total {estimate['total']} valid until {estimate['valid_until']}",
        )
    return get_estimate(store, estimate_id)


def accept_estimate(
    store: Store, *, actor: str, estimate_id: int, decided_at: str | None = None
) -> Estimate:
    actor = require_actor(actor)
    stamp = past_instant_or_now(decided_at, field="decided at")
    with store.transaction():
        estimate = get_estimate(store, estimate_id)
        require_transition(TRANSITIONS, f"estimate {estimate_id}", estimate["status"], "accepted")
        if stamp[:10] > estimate["valid_until"]:
            raise InvalidStateError(
                f"estimate {estimate_id} expired on {estimate['valid_until']};"
                " it can no longer be accepted - revise it instead"
            )
        consent = estimate_consent(store, estimate_id)
        if consent is None:
            raise InvalidStateError(
                f"estimate {estimate_id} has no recorded client consent;"
                " record consent before accepting"
            )
        _move(
            store,
            actor=actor,
            estimate=estimate,
            new_status="accepted",
            update_sql=("UPDATE estimates SET status = 'accepted', decided_at = ? WHERE id = ?"),
            update_params=(stamp, estimate_id),
            detail=f"consent by {consent['accepted_by']} via {consent['channel']}",
        )
    return get_estimate(store, estimate_id)


def decline_estimate(
    store: Store,
    *,
    actor: str,
    estimate_id: int,
    reason: str,
    decided_at: str | None = None,
) -> Estimate:
    actor = require_actor(actor)
    clean_reason = require_text(reason, field="reason", max_length=500)
    stamp = past_instant_or_now(decided_at, field="decided at")
    with store.transaction():
        estimate = get_estimate(store, estimate_id)
        require_transition(TRANSITIONS, f"estimate {estimate_id}", estimate["status"], "declined")
        if estimate_consent(store, estimate_id) is not None:
            raise InvalidStateError(
                f"estimate {estimate_id} already has a recorded consent;"
                " accept it or revise it instead of declining"
            )
        _move(
            store,
            actor=actor,
            estimate=estimate,
            new_status="declined",
            update_sql=(
                "UPDATE estimates SET status = 'declined', decided_at = ?,"
                " decline_reason = ? WHERE id = ?"
            ),
            update_params=(stamp, clean_reason, estimate_id),
            detail=clean_reason,
        )
    return get_estimate(store, estimate_id)


def revise_estimate(
    store: Store,
    *,
    actor: str,
    estimate_id: int,
    title: str | None = None,
    valid_until: str | None = None,
    notes: str | None = None,
) -> Estimate:
    """Supersede a draft or sent estimate with a new draft copy.

    The copy carries the animal, branch, money terms and every line;
    the original keeps its status history and points at its
    replacement, so what the client was shown is never rewritten.
    """
    actor = require_actor(actor)
    with store.transaction():
        estimate = get_estimate(store, estimate_id)
        require_transition(TRANSITIONS, f"estimate {estimate_id}", estimate["status"], "superseded")
        if estimate["deposit_paid_cents"] > 0:
            raise InvalidStateError(
                f"estimate {estimate_id} has a deposit of {estimate['deposit_paid']}"
                " recorded; it cannot be superseded until that is settled"
            )
        valid = estimate["valid_until"]
        if valid_until is not None:
            valid = parse_date(valid_until, field="valid until").isoformat()
        if valid < utc_today().isoformat():
            raise ValidationError("the revision needs a valid until that is not in the past")
        clean_title = (
            require_text(title, field="title", max_length=200)
            if title is not None
            else estimate["title"]
        )
        clean_notes = (
            optional_text(notes, field="notes", max_length=1000)
            if notes is not None
            else estimate["notes"]
        )
        new_id = insert_audited(
            store,
            "INSERT INTO estimates (animal_id, branch_id, title, valid_until,"
            " discount_cents, tax_rate_bps, deposit_cents,"
            " deposit_percent_bps, notes, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                estimate["animal_id"],
                estimate["branch_id"],
                clean_title,
                valid,
                estimate["discount_cents"],
                estimate["tax_rate_bps"],
                estimate["deposit_cents"],
                estimate["deposit_percent_bps"],
                clean_notes,
                actor,
                now_iso(),
            ),
            actor=actor,
            action="create",
            entity="estimate",
            detail=f"revision of estimate {estimate_id}",
        )
        store.connection.execute(
            "INSERT INTO estimate_lines (estimate_id, price_code, medicine_id,"
            " description, quantity, unit_cents, created_at)"
            " SELECT ?, price_code, medicine_id, description, quantity,"
            " unit_cents, ? FROM estimate_lines WHERE estimate_id = ? ORDER BY id",
            (new_id, now_iso(), estimate_id),
        )
        _move(
            store,
            actor=actor,
            estimate=estimate,
            new_status="superseded",
            update_sql=(
                "UPDATE estimates SET status = 'superseded', superseded_by_id = ?" " WHERE id = ?"
            ),
            update_params=(new_id, estimate_id),
            detail=f"superseded by estimate {new_id}",
        )
    return get_estimate(store, new_id)
