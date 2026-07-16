"""Pet health plans: the subscription wellness products on sale.

A plan is priced monthly in integer cents for a term of whole
months and includes counted entitlements per term year -
vaccinations, health checks, parasite treatments - plus a dental
discount percent that applies while an enrolment runs. A plan
belongs to one branch or is network-wide (``branch_id`` NULL);
there is no price or entitlement editing, because enrolments
already sold against a plan must keep the terms they were sold
under - retire the plan and create its successor instead.
Enrolments live in ``vetora.health_plan_enrolments``, the payment
schedule in ``vetora.health_plan_payments``, entitlement use in
``vetora.health_plan_entitlements`` and reporting in
``vetora.health_plan_reporting``.
"""

from __future__ import annotations

from datetime import date, timedelta

from vetora.branches import branch_filter_id, resolve_branch
from vetora.calendar_dates import add_months, anniversary_window
from vetora.common import (
    audit_now,
    fetch_filtered,
    insert_created,
    mutation,
    now_iso,
    result_getter,
)
from vetora.errors import InvalidStateError, ValidationError
from vetora.money import parse_cents, require_non_negative
from vetora.results_health_plans import HealthPlan, health_plan_from_row
from vetora.store import Store
from vetora.validation import require_bounded_int, require_choice, require_text

ENTITLEMENT_TYPES = ("vaccination", "health_check", "parasite_treatment")
# The included-count column each entitlement type draws against; a
# closed map, so SQL fragments built from it are literals.
INCLUDED_COLUMNS = {
    "vaccination": "vaccinations_included",
    "health_check": "health_checks_included",
    "parasite_treatment": "parasite_treatments_included",
}
MAX_MONTHLY_PRICE_CENTS = 10_000_000
MAX_TERM_MONTHS = 60
MAX_INCLUDED = 100

PLAN_SELECT = (
    "SELECT p.id, p.branch_id, b.code AS branch_code, p.code, p.name,"
    " p.monthly_price_cents, p.term_months, p.vaccinations_included,"
    " p.health_checks_included, p.parasite_treatments_included,"
    " p.dental_discount_percent, p.active, p.created_by, p.created_at"
    " FROM health_plans p LEFT JOIN branches b ON b.id = p.branch_id"
)


def term_end(started_on: date, term_months: int) -> date:
    """The last day of a term: the day before its anniversary."""
    return add_months(started_on, term_months) - timedelta(days=1)


def payment_due_dates(started_on: date, term_months: int) -> list[date]:
    """Monthly due dates anchored on the start day, never drifting."""
    return [add_months(started_on, offset) for offset in range(term_months)]


def entitlement_window(started_on: date, ends_on: date, on: date) -> tuple[date, date]:
    """The [start, end] term year containing ``on``, capped at term end.

    Included counts renew each anniversary year of the enrolment,
    so a 24-month plan grants its counts twice; a shorter term is
    one window ending with the term itself.
    """
    window_start, window_end = anniversary_window(started_on, on)
    return window_start, min(window_end - timedelta(days=1), ends_on)


def included_count(plan: HealthPlan, entitlement_type: str) -> int:
    """The per-term-year allowance one entitlement type draws on."""
    require_choice(entitlement_type, ENTITLEMENT_TYPES, field="entitlement type")
    column = INCLUDED_COLUMNS[entitlement_type]
    return int(plan[column])  # type: ignore[literal-required]


def create_health_plan(
    store: Store,
    *,
    actor: str,
    code: str,
    name: str,
    monthly_price: str,
    term_months: int,
    vaccinations_included: int = 0,
    health_checks_included: int = 0,
    parasite_treatments_included: int = 0,
    dental_discount_percent: int = 0,
    branch: str | int | None = None,
) -> HealthPlan:
    """Put a plan on sale; ``branch=None`` sells it network-wide."""
    with mutation(store, actor) as actor:
        clean_code = require_text(code, field="plan code", max_length=64).upper()
        clean_name = require_text(name, field="plan name", max_length=120)
        price_cents = require_non_negative(
            parse_cents(monthly_price, field="monthly price"), field="monthly price"
        )
        if price_cents == 0 or price_cents > MAX_MONTHLY_PRICE_CENTS:
            raise ValidationError("monthly price must be between 0.01 and 100000.00")
        require_bounded_int(term_months, field="term months", minimum=1, maximum=MAX_TERM_MONTHS)
        counts = {
            "vaccinations included": vaccinations_included,
            "health checks included": health_checks_included,
            "parasite treatments included": parasite_treatments_included,
        }
        for field, count in counts.items():
            require_bounded_int(count, field=field, minimum=0, maximum=MAX_INCLUDED)
        require_bounded_int(
            dental_discount_percent, field="dental discount percent", minimum=0, maximum=100
        )
        if sum(counts.values()) + dental_discount_percent == 0:
            raise ValidationError(
                "a health plan must include at least one entitlement or a dental discount"
            )
        branch_id = (
            resolve_branch(store, branch, require_active=True)["id"] if branch is not None else None
        )
        plan_id = insert_created(
            store,
            "INSERT INTO health_plans (branch_id, code, name, monthly_price_cents,"
            " term_months, vaccinations_included, health_checks_included,"
            " parasite_treatments_included, dental_discount_percent, active,"
            " created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
            (
                branch_id,
                clean_code,
                clean_name,
                price_cents,
                term_months,
                vaccinations_included,
                health_checks_included,
                parasite_treatments_included,
                dental_discount_percent,
                actor,
                now_iso(),
            ),
            actor=actor,
            entity="health_plan",
            detail=clean_code,
            conflict=f"health plan code {clean_code} already exists",
        )
    return get_health_plan(store, plan_id)


get_health_plan = result_getter(PLAN_SELECT, "p", "health plan", health_plan_from_row)


def list_health_plans(
    store: Store,
    *,
    branch: str | int | None = None,
    active_only: bool = False,
    limit: int = 200,
) -> list[HealthPlan]:
    """Plans on sale; a branch filter keeps network-wide plans too.

    ``--branch NORTH`` answers "what can NORTH sell", so a plan
    with no branch of its own is included rather than hidden.
    """
    return fetch_filtered(
        store,
        PLAN_SELECT,
        {
            "branch_id": (
                "(p.branch_id IS NULL OR p.branch_id = :branch_id)",
                branch_filter_id(store, branch),
            ),
        },
        extra_where=("p.active = 1",) if active_only else (),
        order="p.code, p.id",
        convert=health_plan_from_row,
        limit=limit,
    )


def set_health_plan_active(store: Store, *, actor: str, plan_id: int, active: bool) -> HealthPlan:
    """Retire or restore a plan; enrolments already sold are untouched."""
    with mutation(store, actor) as actor:
        plan = get_health_plan(store, plan_id)
        if plan["active"] == active:
            state = "active" if active else "inactive"
            raise InvalidStateError(f"health plan {plan['code']} is already {state}")
        store.connection.execute(
            "UPDATE health_plans SET active = ? WHERE id = ?", (1 if active else 0, plan_id)
        )
        audit_now(
            store,
            actor,
            "activate" if active else "deactivate",
            "health_plan",
            plan_id,
            plan["code"],
        )
    return get_health_plan(store, plan_id)
