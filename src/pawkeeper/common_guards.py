"""Shared state-machine and cross-record guards.

Split from ``pawkeeper.common`` so the core mutation/fetch helpers stay
small: status transitions (with their audit entry), consent moves,
and the guards that refuse a link or a placement the record does not
allow live here, in exactly one place each.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pawkeeper.common import now_iso
from pawkeeper.errors import InvalidStateError, ValidationError
from pawkeeper.store import Store
from pawkeeper.validation import require_actor

# The active/paused/completed/cancelled machine wellness enrolments
# and training plans share: either open state completes or cancels,
# and both closed states are final.
PAUSABLE_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "active": ("paused", "completed", "cancelled"),
    "paused": ("active", "completed", "cancelled"),
    "completed": (),
    "cancelled": (),
}


def require_transition(
    transitions: dict[str, tuple[str, ...]], label: str, current: str, new_status: str
) -> None:
    """Refuse a status move the state machine does not allow.

    The one guard behind every ``change_*_status``: the message names
    the record, its current status, and what it may become instead.
    """
    allowed = transitions[current]
    if new_status not in allowed:
        raise InvalidStateError(
            f"{label} is {current} and cannot become {new_status}"
            + (f"; allowed: {', '.join(allowed)}" if allowed else "; it is final")
        )


def require_consent_move(label: str, current: str | None, new_status: str) -> None:
    """Refuse a consent move the granted/declined/revoked machine forbids.

    The one guard behind communication consent and tele-consult
    consent: re-recording the held position refuses, only a granted
    consent can be revoked, and a granted consent is withdrawn by
    revoking it rather than declining after the fact. ``label`` names
    the consent ("owner 3 marketing", "tele consult 2 treatment") so
    each domain's message stays its own.
    """
    if new_status == current:
        raise InvalidStateError(f"{label} consent is already {new_status}")
    if new_status == "revoked" and current != "granted":
        raise InvalidStateError(
            f"{label} consent is {current or 'not recorded'};"
            " only a granted consent can be revoked"
        )
    if new_status == "declined" and current == "granted":
        raise InvalidStateError(
            f"{label} consent is granted;" " revoke it rather than declining after the fact"
        )


def audit_status(
    store: Store, actor: str, entity: str, entity_id: int, current: str, new_status: str
) -> None:
    """The audit entry every status transition writes, in one place."""
    store.audit(actor, "status", entity, entity_id, f"{current} -> {new_status}", now_iso())


def apply_transition(
    store: Store,
    *,
    actor: str,
    entity: str,
    record_id: int,
    label: str,
    current: str,
    transitions: dict[str, tuple[str, ...]],
    new_status: str,
    update_sql: str,
    update_params: tuple[Any, ...],
) -> None:
    """Guard, write and audit one status move, in one place.

    The require-transition, UPDATE, audit-status sequence the plain
    status movers (care plans, wellness enrolments) each repeated;
    movers with stamps or side effects keep their own sequence.
    ``update_sql`` is a closed literal from the caller, never input.
    """
    require_transition(transitions, label, current, new_status)
    store.connection.execute(update_sql, update_params)
    audit_status(store, actor, entity, record_id, current, new_status)


def refuse_overweight(
    *, animal_id: int, weight_grams: int | None, limit: int | None, kind: str, name: str
) -> None:
    """The kennel/area weight-limit guard, in one place.

    A place with a limit refuses an animal with no recorded weight
    just as firmly as one over the limit: unknown is not under.
    """
    if limit is None:
        return
    if weight_grams is None:
        raise ValidationError(
            f"{kind} {name} has a weight limit but animal {animal_id} has no recorded weight"
        )
    if weight_grams > limit:
        raise ValidationError(
            f"animal weighs {weight_grams}g, over {kind} {name} limit of {limit}g"
        )


def require_same_animal(record: Any, animal_id: int, *, label: str) -> None:
    """Refuse a linked record (visit, chart, case...) of another animal.

    The cross-animal guard every domain applies when a caller links
    two records: the link is only meaningful within one animal's
    record, so a mismatch is a validation error naming the link.
    """
    if int(record["animal_id"]) != animal_id:
        raise ValidationError(f"{label} is for a different animal")


def status_step(move: Callable[..., dict[str, Any]], **fixed: Any) -> Callable[..., dict[str, Any]]:
    """A status verb over one guarded move: actor required, rest fixed.

    The submit/approve/lock shape purchase orders and timesheet
    periods share: the verb implies the target status (and any stamp
    column), the caller supplies only the record id.
    """

    def step(store: Store, *, actor: str, **kwargs: Any) -> dict[str, Any]:
        return move(store, actor=require_actor(actor), **fixed, **kwargs)

    return step
