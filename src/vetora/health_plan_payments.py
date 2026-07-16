"""Health plan payments: the monthly instalment schedule.

The schedule is generated whole at enrolment (see
``vetora.health_plan_enrolments``); this module records instalments
being paid and lists what is owed. An instalment's status is
derived from its due and paid dates at read time - ``paid``,
``overdue`` (unpaid past due), ``due`` (unpaid, due today) or
``scheduled`` - so it can never disagree with the dates beside it.
Recording a payment settles exactly one instalment for its full
scheduled amount; part-payments and waivers are billing decisions
that belong on an invoice, not silently on the schedule. Arrears
are unpaid instalments past due on open enrolments: a cancelled
enrolment's remaining schedule is covered by its settlement note,
not chased as arrears.
"""

from __future__ import annotations

from vetora.branches import branch_filter_id
from vetora.common import audit_now, fetch_filtered, mutation, result_getter
from vetora.common_summaries import fetch_overdue
from vetora.errors import InvalidStateError, ValidationError
from vetora.money import format_cents
from vetora.results_health_plans import (
    ArrearsPayment,
    PlanPayment,
    arrears_payment_from_row,
    plan_payment_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_past_or_today,
    require_choice,
    require_positive_id,
    require_text,
)

PAYMENT_STATUSES = ("scheduled", "due", "overdue", "paid")

_STATUS_CASE = (
    "CASE WHEN pay.paid_on IS NOT NULL THEN 'paid'"
    " WHEN pay.due_on < {today} THEN 'overdue'"
    " WHEN pay.due_on = {today} THEN 'due' ELSE 'scheduled' END"
)


def _payment_select(today: str) -> str:
    """The payment SELECT judged against ``today`` (a closed literal)."""
    # ``today`` is one of two closed literals from this module.
    return (
        "SELECT pay.id, pay.enrolment_id, e.animal_id,"  # noqa: S608
        " a.name AS animal_name, a.owner_id, o.full_name AS owner_name,"
        " p.code AS plan_code, e.branch_id, b.code AS branch_code,"
        " pay.sequence, pay.due_on, pay.amount_cents, pay.paid_on,"
        " pay.payment_method, pay.reference, pay.recorded_by,"
        f" {_STATUS_CASE.format(today=today)} AS status, pay.created_at"
        " FROM plan_payments pay"
        " JOIN plan_enrolments e ON e.id = pay.enrolment_id"
        " JOIN animals a ON a.id = e.animal_id"
        " JOIN owners o ON o.id = a.owner_id"
        " JOIN health_plans p ON p.id = e.plan_id"
        " JOIN branches b ON b.id = e.branch_id"
    )


PAYMENT_SELECT = _payment_select("date('now')")
_STATUS_TODAY = _STATUS_CASE.format(today="date('now')")


get_plan_payment = result_getter(
    PAYMENT_SELECT, "pay", "plan payment", plan_payment_from_row, id_field="payment id"
)


def list_plan_payments(
    store: Store,
    *,
    enrolment_id: int | None = None,
    status: str | None = None,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[PlanPayment]:
    if enrolment_id is not None:
        require_positive_id(enrolment_id, field="enrolment id")
    require_choice(status, PAYMENT_STATUSES, field="status")
    return fetch_filtered(
        store,
        PAYMENT_SELECT,
        {
            "enrolment_id": ("pay.enrolment_id = :enrolment_id", enrolment_id),
            "status": (_STATUS_TODAY + " = :status", status),
            "branch_id": ("e.branch_id = :branch_id", branch_filter_id(store, branch)),
        },
        order="pay.due_on, pay.id",
        convert=plan_payment_from_row,
        limit=limit,
    )


def record_plan_payment(
    store: Store,
    *,
    actor: str,
    payment_id: int,
    paid_on: str | None = None,
    payment_method: str = "card",
    reference: str | None = None,
) -> PlanPayment:
    """Settle one instalment in full, audited with its amount."""
    with mutation(store, actor) as actor:
        paid = parse_past_or_today(paid_on, field="paid on")
        method = require_text(payment_method, field="payment method", max_length=60)
        clean_reference = optional_text(reference, field="reference", max_length=120)
        payment = get_plan_payment(store, payment_id)
        if payment["paid_on"] is not None:
            raise InvalidStateError(
                f"plan payment {payment_id} was already paid on {payment['paid_on']}"
            )
        started_on = store.connection.execute(
            "SELECT started_on FROM plan_enrolments WHERE id = ?", (payment["enrolment_id"],)
        ).fetchone()[0]
        if paid.isoformat() < str(started_on):
            raise ValidationError("paid on must not be before the enrolment started")
        store.connection.execute(
            "UPDATE plan_payments SET paid_on = ?, payment_method = ?,"
            " reference = ?, recorded_by = ? WHERE id = ?",
            (paid.isoformat(), method, clean_reference, actor, payment_id),
        )
        audit_now(
            store,
            actor,
            "pay",
            "plan_payment",
            payment_id,
            f"{payment['plan_code']} #{payment['sequence']}"
            f" {format_cents(payment['amount_cents'])} {method}",
        )
    return get_plan_payment(store, payment_id)


def plan_arrears(
    store: Store,
    *,
    as_of: str | None = None,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[ArrearsPayment]:
    """Unpaid instalments past due on open enrolments, oldest first."""
    rows = fetch_overdue(
        store,
        _payment_select(":today") + " WHERE pay.paid_on IS NULL AND pay.due_on < :today"
        " AND e.status IN ('active', 'paused')"
        " AND (:branch_id IS NULL OR e.branch_id = :branch_id)"
        " ORDER BY pay.due_on, pay.id",
        {"branch_id": branch_filter_id(store, branch)},
        arrears_payment_from_row,
        as_of=as_of,
        limit=limit,
        due_field="due_on",
        field="due on",
    )
    return rows  # type: ignore[no-any-return]
