"""Health plan enrolments: one animal subscribed to one plan.

Enrolling snapshots the monthly price, derives the term end and
generates the whole monthly payment schedule in the same
transaction, so an enrolment never exists without its instalments.
One open enrolment per animal: a previous term that has already
ended is swept to ``completed`` (audited) to make room, while a
term still running refuses the new enrolment outright. Pausing
freezes entitlement use (see ``vetora.health_plan_entitlements``)
but not the payment schedule or the term end - a paused plan still
ends on the date the client signed for. Cancelling requires the
reason and the settlement note agreed with the client; the
paid-to-date, value-used and variance figures beside them are
derived from payments and usage, never typed in.
"""

from __future__ import annotations

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import (
    audit_now,
    fetch_filtered,
    insert_or_conflict,
    mutation,
    now_iso,
    result_getter,
)
from vetora.errors import ConflictError, InvalidStateError, ValidationError
from vetora.health_plans import get_health_plan, payment_due_dates, term_end
from vetora.money import format_cents
from vetora.registry import get_animal, require_living_animal
from vetora.results_health_plans import PlanEnrolment, plan_enrolment_from_row
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_past_or_today,
    require_choice,
    require_positive_id,
    require_text,
    utc_today,
)

ENROLMENT_STATUSES = ("active", "paused", "cancelled", "completed")
OPEN_STATUSES = ("active", "paused")

# Presented status derives completed from the term end; the stored
# status rides beside it. Money aggregates are subqueries over the
# schedule and usage rows, so they cannot drift from either.
ENROLMENT_SELECT = (
    "SELECT e.id, e.animal_id, a.name AS animal_name, a.owner_id,"
    " o.full_name AS owner_name, e.plan_id, p.code AS plan_code,"
    " p.name AS plan_name, e.branch_id, b.code AS branch_code,"
    " e.started_on, e.ends_on, e.monthly_price_cents,"
    " CASE WHEN e.status IN ('active', 'paused')"
    " AND e.ends_on < date('now') THEN 'completed' ELSE e.status END"
    " AS status, e.status AS stored_status, e.payment_method_note,"
    " e.cancel_reason, e.settlement_note, e.cancelled_on,"
    " COALESCE((SELECT SUM(amount_cents) FROM plan_payments"
    "           WHERE enrolment_id = e.id), 0) AS payments_total_cents,"
    " COALESCE((SELECT SUM(amount_cents) FROM plan_payments"
    "           WHERE enrolment_id = e.id AND paid_on IS NOT NULL), 0)"
    " AS paid_to_date_cents,"
    " COALESCE((SELECT SUM(amount_cents) FROM plan_payments"
    "           WHERE enrolment_id = e.id AND paid_on IS NULL), 0)"
    " AS outstanding_cents,"
    " COALESCE((SELECT SUM(value_cents) FROM plan_entitlement_usage"
    "           WHERE enrolment_id = e.id), 0) AS value_used_cents,"
    " COALESCE((SELECT SUM(amount_cents) FROM plan_payments"
    "           WHERE enrolment_id = e.id AND paid_on IS NOT NULL), 0)"
    " - COALESCE((SELECT SUM(value_cents) FROM plan_entitlement_usage"
    "             WHERE enrolment_id = e.id), 0)"
    " AS settlement_variance_cents,"
    " e.created_by, e.created_at"
    " FROM plan_enrolments e JOIN animals a ON a.id = e.animal_id"
    " JOIN owners o ON o.id = a.owner_id"
    " JOIN health_plans p ON p.id = e.plan_id"
    " JOIN branches b ON b.id = e.branch_id"
)


def enrol_in_health_plan(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    plan_id: int,
    started_on: str | None = None,
    branch: str | int | None = None,
    payment_method_note: str | None = None,
) -> PlanEnrolment:
    with mutation(store, actor) as actor:
        require_positive_id(animal_id, field="animal id")
        require_positive_id(plan_id, field="plan id")
        started = parse_past_or_today(started_on, field="started on")
        note = optional_text(payment_method_note, field="payment method note", max_length=200)
        animal = get_animal(store, animal_id)
        require_living_animal(store, animal_id, what="health plan")
        plan = get_health_plan(store, plan_id)
        if not plan["active"]:
            raise InvalidStateError(f"health plan {plan['code']} is inactive")
        if plan["branch_id"] is not None:
            if branch is not None and resolve_branch(store, branch)["id"] != plan["branch_id"]:
                raise ValidationError(
                    f"health plan {plan['code']} is sold at branch" f" {plan['branch_code']} only"
                )
            branch_id = int(plan["branch_id"])
        else:
            branch_id = resolve_branch(store, branch, require_active=True)["id"]
        _sweep_completed(store, actor=actor, animal_id=animal_id, started_on=started.isoformat())
        ends = term_end(started, plan["term_months"])
        enrolment_id = insert_or_conflict(
            store,
            "INSERT INTO plan_enrolments (animal_id, plan_id, branch_id,"
            " started_on, ends_on, monthly_price_cents, status,"
            " payment_method_note, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)",
            (
                animal_id,
                plan_id,
                branch_id,
                started.isoformat(),
                ends.isoformat(),
                plan["monthly_price_cents"],
                note,
                actor,
                now_iso(),
            ),
            conflict=f"animal {animal_id} ({animal['name']}) already has an open"
            " health plan enrolment",
        )
        stamp = now_iso()
        store.connection.executemany(
            "INSERT INTO plan_payments (enrolment_id, sequence, due_on,"
            " amount_cents, created_at) VALUES (?, ?, ?, ?, ?)",
            [
                (enrolment_id, sequence, due.isoformat(), plan["monthly_price_cents"], stamp)
                for sequence, due in enumerate(
                    payment_due_dates(started, plan["term_months"]), start=1
                )
            ],
        )
        audit_now(
            store,
            actor,
            "create",
            "plan_enrolment",
            enrolment_id,
            f"{plan['code']} {started.isoformat()}..{ends.isoformat()}"
            f" {plan['term_months']} payments",
        )
    return get_plan_enrolment(store, enrolment_id)


def _sweep_completed(store: Store, *, actor: str, animal_id: int, started_on: str) -> None:
    """Close ended open enrolments so the animal can re-enrol.

    A term still running at the new start date is a conflict the
    partial unique index would also catch; naming it here gives
    the operator the enrolment to pause or cancel first.
    """
    rows = store.connection.execute(
        "SELECT id, ends_on FROM plan_enrolments WHERE animal_id = ?"
        " AND status IN ('active', 'paused') ORDER BY id",
        (animal_id,),
    ).fetchall()
    for row in rows:
        if str(row["ends_on"]) >= started_on:
            raise ConflictError(
                f"animal {animal_id} already has an open health plan enrolment"
                f" {int(row['id'])} running until {row['ends_on']}"
            )
        store.connection.execute(
            "UPDATE plan_enrolments SET status = 'completed' WHERE id = ?", (int(row["id"]),)
        )
        audit_now(
            store, actor, "complete", "plan_enrolment", int(row["id"]), f"ended {row['ends_on']}"
        )


get_plan_enrolment = result_getter(
    ENROLMENT_SELECT, "e", "plan enrolment", plan_enrolment_from_row, id_field="enrolment id"
)


def list_plan_enrolments(
    store: Store,
    *,
    animal_id: int | None = None,
    plan_id: int | None = None,
    status: str | None = None,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[PlanEnrolment]:
    if animal_id is not None:
        require_positive_id(animal_id, field="animal id")
    if plan_id is not None:
        require_positive_id(plan_id, field="plan id")
    require_choice(status, ENROLMENT_STATUSES, field="status")
    return fetch_filtered(
        store,
        ENROLMENT_SELECT,
        {
            "animal_id": ("e.animal_id = :animal_id", animal_id),
            "plan_id": ("e.plan_id = :plan_id", plan_id),
            "status": (
                "(CASE WHEN e.status IN ('active', 'paused')"
                " AND e.ends_on < date('now') THEN 'completed'"
                " ELSE e.status END) = :status",
                status,
            ),
            "branch_id": ("e.branch_id = :branch_id", branch_filter_id(store, branch)),
        },
        order="e.ends_on, e.id",
        convert=plan_enrolment_from_row,
        limit=limit,
    )


def _require_open(enrolment: PlanEnrolment, verb: str) -> None:
    if enrolment["stored_status"] not in OPEN_STATUSES:
        raise InvalidStateError(
            f"plan enrolment {enrolment['id']} is {enrolment['stored_status']}"
            f" and cannot be {verb}"
        )
    if enrolment["ends_on"] < utc_today().isoformat():
        raise InvalidStateError(
            f"plan enrolment {enrolment['id']} completed on {enrolment['ends_on']}"
            f" and cannot be {verb}"
        )


def change_plan_enrolment_status(
    store: Store, *, actor: str, enrolment_id: int, new_status: str
) -> PlanEnrolment:
    """Pause an active enrolment or resume a paused one."""
    with mutation(store, actor) as actor:
        require_choice(new_status, OPEN_STATUSES, field="status")
        enrolment = get_plan_enrolment(store, enrolment_id)
        _require_open(enrolment, "paused" if new_status == "paused" else "resumed")
        if enrolment["stored_status"] == new_status:
            raise InvalidStateError(f"plan enrolment {enrolment_id} is already {new_status}")
        store.connection.execute(
            "UPDATE plan_enrolments SET status = ? WHERE id = ?", (new_status, enrolment_id)
        )
        audit_now(
            store,
            actor,
            "pause" if new_status == "paused" else "resume",
            "plan_enrolment",
            enrolment_id,
            enrolment["plan_code"],
        )
    return get_plan_enrolment(store, enrolment_id)


def cancel_plan_enrolment(
    store: Store,
    *,
    actor: str,
    enrolment_id: int,
    reason: str,
    settlement_note: str,
    cancelled_on: str | None = None,
) -> PlanEnrolment:
    """Cancel with the agreed settlement recorded beside the variance."""
    with mutation(store, actor) as actor:
        clean_reason = require_text(reason, field="cancel reason", max_length=500)
        clean_settlement = require_text(settlement_note, field="settlement note", max_length=500)
        cancelled = parse_past_or_today(cancelled_on, field="cancelled on")
        enrolment = get_plan_enrolment(store, enrolment_id)
        if enrolment["stored_status"] not in OPEN_STATUSES:
            raise InvalidStateError(
                f"plan enrolment {enrolment_id} is {enrolment['stored_status']}"
                " and cannot be cancelled"
            )
        if cancelled.isoformat() < enrolment["started_on"]:
            raise ValidationError("cancelled on must not be before the enrolment started")
        if cancelled.isoformat() > enrolment["ends_on"]:
            raise InvalidStateError(
                f"plan enrolment {enrolment_id} completed on {enrolment['ends_on']}"
                " before the cancellation date"
            )
        store.connection.execute(
            "UPDATE plan_enrolments SET status = 'cancelled', cancel_reason = ?,"
            " settlement_note = ?, cancelled_on = ? WHERE id = ?",
            (clean_reason, clean_settlement, cancelled.isoformat(), enrolment_id),
        )
        audit_now(
            store,
            actor,
            "cancel",
            "plan_enrolment",
            enrolment_id,
            f"{clean_reason}; paid {format_cents(enrolment['paid_to_date_cents'])}"
            f" value used {format_cents(enrolment['value_used_cents'])}"
            f" variance {format_cents(enrolment['settlement_variance_cents'])}",
        )
    return get_plan_enrolment(store, enrolment_id)
