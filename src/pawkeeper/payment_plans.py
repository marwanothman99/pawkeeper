"""Payment plans: a client's debt spread over instalments.

Creating a plan snapshots the debt derived from invoice balances
at agreement time; the instalment schedule sums to that snapshot
exactly, the division remainder riding on the last instalment,
weekly or monthly from the start date (the first instalment falls
due on it). Payments are recorded against instalments, partial
payments accumulating until the instalment settles; paying the
last one completes the plan. ``defaulted`` is derived at read
time - an instalment more than fourteen days overdue on a plan
still stored active - never stored, so paying the arrears cures
it without a status rewrite. A client holds one open plan at a
time; a defaulted plan must be cured or cancelled before another
is agreed.
"""

from __future__ import annotations

from datetime import timedelta

from pawkeeper.calendar_dates import add_months
from pawkeeper.common import (
    audit_now,
    fetch_filtered,
    fetch_limited,
    fetch_results,
    insert_created,
    mutating,
    now_iso,
)
from pawkeeper.common_guards import audit_status
from pawkeeper.credit_control import require_owner_debt
from pawkeeper.errors import InvalidStateError, NotFoundError, ValidationError
from pawkeeper.money import format_cents, parse_cents
from pawkeeper.registry import get_owner
from pawkeeper.results_credit import (
    PaymentPlan,
    PaymentPlanInstalment,
    instalment_from_row,
    payment_plan_from_row,
)
from pawkeeper.store import Store
from pawkeeper.validation import (
    parse_as_of,
    parse_date,
    parse_past_or_today,
    require_bounded_int,
    require_choice,
    require_positive_id,
    require_text,
    utc_today,
)

FREQUENCIES = ("weekly", "monthly")
PLAN_STATUSES = ("active", "completed", "defaulted", "cancelled")
MAX_INSTALMENTS = 60
DEFAULT_AFTER_DAYS = 14

_PLAN_SELECT = (
    "SELECT p.id, p.owner_id, o.full_name AS owner_name, p.total_cents,"  # noqa: S608
    " p.instalments_count, p.frequency, p.started_on,"
    " CASE WHEN p.status IN ('completed', 'cancelled') THEN p.status"
    "  WHEN EXISTS (SELECT 1 FROM payment_plan_instalments pi"
    "   WHERE pi.plan_id = p.id AND pi.paid_on IS NULL"
    f"   AND pi.due_on < date(:as_of, '-{DEFAULT_AFTER_DAYS} days'))"
    "  THEN 'defaulted' ELSE 'active' END AS status,"
    " p.cancel_reason,"
    " COALESCE(SUM(pi.paid_amount_cents), 0) AS paid_cents,"
    " p.total_cents - COALESCE(SUM(pi.paid_amount_cents), 0) AS remaining_cents,"
    " COUNT(pi.paid_on) AS instalments_paid,"
    " COALESCE(SUM(pi.paid_on IS NULL AND pi.due_on < :as_of), 0)"
    "  AS overdue_instalments,"
    " COALESCE(MAX(CASE WHEN pi.paid_on IS NULL AND pi.due_on < :as_of"
    "  THEN CAST(julianday(:as_of) - julianday(pi.due_on) AS INTEGER) END), 0)"
    "  AS max_days_overdue,"
    " MIN(CASE WHEN pi.paid_on IS NULL THEN pi.due_on END) AS next_due_on,"
    " p.created_by, p.created_at FROM payment_plans p"
    " JOIN owners o ON o.id = p.owner_id"
    " LEFT JOIN payment_plan_instalments pi ON pi.plan_id = p.id"
)
_INSTALMENT_SELECT = (
    "SELECT pi.id, pi.plan_id, pi.sequence, pi.due_on, pi.amount_cents,"
    " pi.paid_on, pi.paid_amount_cents,"
    " CASE WHEN pi.paid_on IS NOT NULL THEN 'paid'"
    "  WHEN pi.paid_amount_cents IS NOT NULL THEN 'partial'"
    "  WHEN pi.due_on < :as_of THEN 'overdue' ELSE 'due' END AS state,"
    " CASE WHEN pi.paid_on IS NULL AND pi.due_on < :as_of"
    "  THEN CAST(julianday(:as_of) - julianday(pi.due_on) AS INTEGER)"
    "  ELSE 0 END AS days_overdue"
    " FROM payment_plan_instalments pi"
)


def get_payment_plan(
    store: Store, plan_id: int | None = None, *, as_of: str | None = None, **named: int
) -> PaymentPlan:
    if plan_id is None:
        plan_id = next(iter(named.values()))
    require_positive_id(plan_id, field="payment plan id")
    rows = fetch_results(
        store,
        _PLAN_SELECT + " WHERE p.id = :plan_id GROUP BY p.id",
        {"plan_id": plan_id, "as_of": parse_as_of(as_of).isoformat()},
        convert=payment_plan_from_row,
    )
    if not rows:
        raise NotFoundError(f"payment plan {plan_id} does not exist")
    return rows[0]


def list_payment_plans(
    store: Store,
    *,
    owner_id: int | None = None,
    status: str | None = None,
    as_of: str | None = None,
    limit: int = 200,
) -> list[PaymentPlan]:
    require_choice(status, PLAN_STATUSES, field="status", include_value=False)
    if owner_id is not None:
        get_owner(store, owner_id)
    return fetch_filtered(
        store,
        f"SELECT * FROM ({_PLAN_SELECT} GROUP BY p.id)",  # noqa: S608 - closed literal
        {
            "owner_id": ("owner_id = :owner_id", owner_id),
            "status": ("status = :status", status),
        },
        order="started_on DESC, id DESC",
        convert=payment_plan_from_row,
        limit=limit,
        params={"as_of": parse_as_of(as_of).isoformat()},
    )


@mutating
def create_payment_plan(
    store: Store,
    *,
    actor: str,
    owner_id: int,
    instalments: int,
    frequency: str,
    started_on: str | None = None,
) -> PaymentPlan:
    require_choice(frequency, FREQUENCIES, field="frequency", include_value=False)
    count = require_bounded_int(
        instalments, field="instalments", minimum=1, maximum=MAX_INSTALMENTS
    )
    start = parse_date(started_on, field="started on") if started_on else utc_today()
    get_owner(store, owner_id)
    total = require_owner_debt(store, owner_id)
    if total < count:
        raise ValidationError(
            f"debt {format_cents(total)} cannot spread over {count} instalments"
            " of at least 0.01 each"
        )
    open_plan = store.connection.execute(
        "SELECT id FROM payment_plans WHERE owner_id = ? AND status = 'active'"
        " ORDER BY id LIMIT 1",
        (owner_id,),
    ).fetchone()
    if open_plan is not None:
        raise InvalidStateError(
            f"owner {owner_id} already has open payment plan {int(open_plan[0])}"
        )
    plan_id = insert_created(
        store,
        "INSERT INTO payment_plans (owner_id, total_cents, instalments_count,"
        " frequency, started_on, status, created_by, created_at)"
        " VALUES (?, ?, ?, ?, ?, 'active', ?, ?)",
        (owner_id, total, count, frequency, start.isoformat(), actor, now_iso()),
        actor=actor,
        entity="payment_plan",
        detail=f"{format_cents(total)} over {count} {frequency} instalments",
    )
    base, remainder = divmod(total, count)
    schedule = [
        (
            plan_id,
            sequence,
            (
                start + timedelta(days=7 * (sequence - 1))
                if frequency == "weekly"
                else add_months(start, sequence - 1)
            ).isoformat(),
            base + (remainder if sequence == count else 0),
        )
        for sequence in range(1, count + 1)
    ]
    store.connection.executemany(
        "INSERT INTO payment_plan_instalments (plan_id, sequence, due_on, amount_cents)"
        " VALUES (?, ?, ?, ?)",
        schedule,
    )
    return get_payment_plan(store, plan_id, as_of=start.isoformat())


def list_instalments(
    store: Store, *, plan_id: int, as_of: str | None = None, limit: int = 200
) -> list[PaymentPlanInstalment]:
    get_payment_plan(store, plan_id, as_of=as_of)
    return fetch_limited(
        store,
        _INSTALMENT_SELECT + " WHERE pi.plan_id = :plan_id ORDER BY pi.sequence",
        {"plan_id": plan_id, "as_of": parse_as_of(as_of).isoformat()},
        instalment_from_row,
        limit,
    )


@mutating
def pay_instalment(
    store: Store,
    *,
    actor: str,
    plan_id: int,
    sequence: int,
    amount: str,
    paid_on: str | None = None,
) -> PaymentPlan:
    cents = parse_cents(amount, field="amount")
    if cents <= 0:
        raise ValidationError("payment amount must be positive")
    paid_date = parse_past_or_today(paid_on, field="paid on")
    plan = get_payment_plan(store, plan_id)
    if plan["status"] in ("completed", "cancelled"):
        raise InvalidStateError(f"payment plan {plan_id} is {plan['status']}")
    if paid_date.isoformat() < plan["started_on"]:
        raise ValidationError("paid on must not be before the plan starts")
    row = store.connection.execute(
        "SELECT id, amount_cents, paid_amount_cents FROM payment_plan_instalments"
        " WHERE plan_id = ? AND sequence = ?",
        (plan_id, sequence),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"payment plan {plan_id} has no instalment {sequence}")
    remaining = int(row[1]) - int(row[2] or 0)
    if remaining <= 0:
        raise InvalidStateError(f"instalment {sequence} of plan {plan_id} is already paid")
    if cents > remaining:
        raise ValidationError(
            f"payment {format_cents(cents)} exceeds the instalment balance"
            f" {format_cents(remaining)}"
        )
    settled = cents == remaining
    store.connection.execute(
        "UPDATE payment_plan_instalments SET paid_amount_cents ="
        " COALESCE(paid_amount_cents, 0) + ?, paid_on = ? WHERE id = ?",
        (cents, paid_date.isoformat() if settled else None, int(row[0])),
    )
    audit_now(
        store,
        actor,
        "pay",
        "payment_plan",
        plan_id,
        f"instalment {sequence}: {format_cents(cents)}",
    )
    unpaid = store.connection.execute(
        "SELECT COUNT(*) FROM payment_plan_instalments WHERE plan_id = ? AND paid_on IS NULL",
        (plan_id,),
    ).fetchone()[0]
    if int(unpaid) == 0:
        store.connection.execute(
            "UPDATE payment_plans SET status = 'completed' WHERE id = ?", (plan_id,)
        )
        audit_status(store, actor, "payment_plan", plan_id, plan["status"], "completed")
    return get_payment_plan(store, plan_id)


@mutating
def cancel_payment_plan(store: Store, *, actor: str, plan_id: int, reason: str) -> PaymentPlan:
    clean_reason = require_text(reason, field="cancel reason", max_length=500)
    plan = get_payment_plan(store, plan_id)
    if plan["status"] in ("completed", "cancelled"):
        raise InvalidStateError(f"payment plan {plan_id} is already {plan['status']}")
    store.connection.execute(
        "UPDATE payment_plans SET status = 'cancelled', cancel_reason = ? WHERE id = ?",
        (clean_reason, plan_id),
    )
    audit_status(store, actor, "payment_plan", plan_id, plan["status"], "cancelled")
    audit_now(store, actor, "cancel", "payment_plan", plan_id, clean_reason)
    return get_payment_plan(store, plan_id)
