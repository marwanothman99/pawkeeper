"""Debt chases: the recorded pursuit of a client's derived debt.

Stages progress reminder -> first notice -> final notice ->
referral. A chase may repeat or step back a stage (a fresh
reminder after a payment plan, say), but it may not skip ahead:
the first chase is a reminder, and referral needs a final notice
behind it unless a manager override reason is recorded with the
chase itself, so the exception is audited rather than silent.
Chasing a client who owes nothing refuses, as does backdating a
chase before the previous one.
"""

from __future__ import annotations

from pawkeeper.common import (
    fetch_filtered,
    fetch_limited,
    insert_created,
    mutating,
    now_iso,
    result_getter,
)
from pawkeeper.credit_control import DEBT_WHERE, require_owner_debt
from pawkeeper.errors import InvalidStateError, ValidationError
from pawkeeper.registry import get_owner
from pawkeeper.results_credit import DebtChase, chase_from_row
from pawkeeper.store import Store
from pawkeeper.validation import (
    optional_text,
    parse_as_of,
    parse_date,
    past_instant_or_now,
    require_choice,
    require_text,
)

CHANNELS = ("email", "phone", "letter", "sms", "in_person")
STAGES = ("reminder", "first_notice", "final_notice", "referral")

_CHASE_SELECT = (
    "SELECT dc.id, dc.owner_id, o.full_name AS owner_name, dc.chased_at,"
    " dc.channel, dc.stage, dc.outcome, dc.next_action_on,"
    " dc.override_reason, dc.created_by, dc.created_at FROM debt_chases dc"
    " JOIN owners o ON o.id = dc.owner_id"
)

get_debt_chase = result_getter(_CHASE_SELECT, "dc", "debt chase", chase_from_row)


@mutating
def record_debt_chase(
    store: Store,
    *,
    actor: str,
    owner_id: int,
    channel: str,
    stage: str,
    outcome: str,
    chased_at: str | None = None,
    next_action_on: str | None = None,
    override_reason: str | None = None,
) -> DebtChase:
    require_choice(channel, CHANNELS, field="channel", include_value=False)
    require_choice(stage, STAGES, field="stage", include_value=False)
    clean_outcome = require_text(outcome, field="outcome", max_length=500)
    clean_override = optional_text(override_reason, field="override reason", max_length=500)
    if clean_override is not None and stage != "referral":
        raise ValidationError("an override reason only applies to a referral")
    stamp = past_instant_or_now(chased_at, field="chased at")
    next_action = (
        parse_date(next_action_on, field="next action on").isoformat() if next_action_on else None
    )
    if next_action is not None and next_action < stamp[:10]:
        raise ValidationError("next action on must not be before the chase")
    get_owner(store, owner_id)
    require_owner_debt(store, owner_id)
    latest = store.connection.execute(
        "SELECT stage, chased_at FROM debt_chases WHERE owner_id = ?"
        " ORDER BY chased_at DESC, id DESC LIMIT 1",
        (owner_id,),
    ).fetchone()
    if latest is not None and stamp < str(latest[1]):
        raise ValidationError("chased at must not be before the previous chase")
    latest_index = STAGES.index(str(latest[0])) if latest is not None else -1
    if STAGES.index(stage) > latest_index + 1 and clean_override is None:
        expected = STAGES[latest_index + 1]
        raise InvalidStateError(
            f"chase stages progress in order; the next stage for owner {owner_id}"
            f" is {expected}, not {stage}"
            + (
                " (a referral without a final notice needs an override reason)"
                if stage == "referral"
                else ""
            )
        )
    chase_id = insert_created(
        store,
        "INSERT INTO debt_chases (owner_id, chased_at, channel, stage, outcome,"
        " next_action_on, override_reason, created_by, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            owner_id,
            stamp,
            channel,
            stage,
            clean_outcome,
            next_action,
            clean_override,
            actor,
            now_iso(),
        ),
        actor=actor,
        entity="debt_chase",
        detail=f"{stage} by {channel}",
    )
    return get_debt_chase(store, chase_id)


def list_debt_chases(store: Store, *, owner_id: int, limit: int = 200) -> list[DebtChase]:
    get_owner(store, owner_id)
    return fetch_filtered(
        store,
        _CHASE_SELECT,
        {"owner_id": ("dc.owner_id = :owner_id", owner_id)},
        order="dc.chased_at, dc.id",
        convert=chase_from_row,
        limit=limit,
    )


def due_debt_chases(store: Store, *, as_of: str | None = None, limit: int = 200) -> list[DebtChase]:
    """Latest chases whose next action is due and whose debt remains."""
    return fetch_limited(
        store,
        _CHASE_SELECT + " WHERE dc.next_action_on IS NOT NULL AND dc.next_action_on <= :as_of"  # noqa: S608
        " AND NOT EXISTS (SELECT 1 FROM debt_chases later"
        "  WHERE later.owner_id = dc.owner_id"
        "  AND (later.chased_at > dc.chased_at"
        "       OR (later.chased_at = dc.chased_at AND later.id > dc.id)))"
        " AND EXISTS (SELECT 1 FROM invoices i"
        "  JOIN invoice_totals t ON t.id = i.id"
        f"  WHERE i.owner_id = dc.owner_id AND {DEBT_WHERE})"
        " ORDER BY dc.next_action_on, dc.id",
        {"as_of": parse_as_of(as_of, limit=limit).isoformat()},
        chase_from_row,
        limit,
    )
