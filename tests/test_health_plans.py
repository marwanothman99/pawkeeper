"""Pet health plans: products, enrolments, payments, entitlements."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from tests.conftest import (
    ACTOR,
    actor_values,
    assert_export_only,
    create_second_animal,
    database_at_schema,
    err_cli_as,
    ok_json_as,
    quality_findings,
    raw_sql,
    seed_legacy_owner,
    seeded_cli_db,
    table_names,
)

from vetora.branches import create_branch
from vetora.death import record_death
from vetora.errors import (
    ConflictError,
    InvalidStateError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from vetora.health import health_report
from vetora.health_plan_enrolments import (
    cancel_plan_enrolment,
    change_plan_enrolment_status,
    enrol_in_health_plan,
    get_plan_enrolment,
    list_plan_enrolments,
)
from vetora.health_plan_entitlements import (
    entitlement_balance,
    get_entitlement_usage,
    list_entitlement_usage,
    record_entitlement_usage,
)
from vetora.health_plan_payments import (
    get_plan_payment,
    list_plan_payments,
    plan_arrears,
    record_plan_payment,
)
from vetora.health_plan_reporting import (
    branch_plan_summary,
    health_plan_summary,
    plan_revenue,
    renewal_due,
)
from vetora.health_plans import (
    create_health_plan,
    get_health_plan,
    list_health_plans,
    set_health_plan_active,
)
from vetora.permissions import authorize, create_actor, set_strict_actor
from vetora.results_health_plans import (
    ArrearsPayment,
    BranchPlanSummary,
    EntitlementBalance,
    EntitlementUsage,
    HealthPlan,
    HealthPlanSummary,
    PlanEnrolment,
    PlanPayment,
    PlanRevenueRow,
    RenewalDueEnrolment,
)
from vetora.store import Store


def plan(store: Store, **overrides: object) -> dict[str, Any]:
    values: dict[str, object] = {
        "code": "WELL12",
        "name": "Wellness 12",
        "monthly_price": "25.00",
        "term_months": 12,
        "vaccinations_included": 2,
        "health_checks_included": 2,
        "parasite_treatments_included": 4,
        "dental_discount_percent": 10,
    }
    return dict(create_health_plan(store, **actor_values(overrides, **values)))  # type: ignore[arg-type]


def enrol(store: Store, clinic: dict[str, int], plan_id: int = 1, **overrides: object) -> Any:
    values: dict[str, object] = {
        "animal_id": clinic["animal_id"],
        "plan_id": plan_id,
        "started_on": "2026-06-01",
    }
    return enrol_in_health_plan(store, **actor_values(overrides, **values))  # type: ignore[arg-type]


def test_plan_create_list_show_and_key_pin(store: Store, clinic: dict[str, int]) -> None:
    row = plan(store)
    assert set(row) == set(HealthPlan.__annotations__)
    assert row["code"] == "WELL12" and row["monthly_price"] == "25.00"
    assert row["branch_id"] is None and row["branch_code"] is None
    assert row["active"] is True and row["term_months"] == 12
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    branch_plan = plan(store, code="north6", name="North 6", branch="NORTH", term_months=6)
    assert branch_plan["code"] == "NORTH6" and branch_plan["branch_code"] == "NORTH"
    # A branch filter answers what that branch can sell: its own
    # plans plus the network-wide ones.
    assert [p["code"] for p in list_health_plans(store, branch="NORTH")] == ["NORTH6", "WELL12"]
    assert [p["code"] for p in list_health_plans(store, branch="MAIN")] == ["WELL12"]
    assert get_health_plan(store, branch_plan["id"])["name"] == "North 6"
    with pytest.raises(ConflictError, match="already exists"):
        plan(store, code="well12")
    with pytest.raises(NotFoundError, match="health plan 99"):
        get_health_plan(store, 99)
    with pytest.raises(ValidationError, match="positive id"):
        get_health_plan(store, 0)


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"code": " "}, "plan code"),
        ({"name": ""}, "plan name"),
        ({"monthly_price": "0"}, "monthly price must be between"),
        ({"monthly_price": "-5.00"}, "must not be negative"),
        ({"monthly_price": "100000.01"}, "monthly price must be between"),
        ({"monthly_price": "25.005"}, "at most two places"),
        ({"term_months": 0}, "term months"),
        ({"term_months": 61}, "term months"),
        ({"vaccinations_included": -1}, "vaccinations included"),
        ({"health_checks_included": 101}, "health checks included"),
        ({"parasite_treatments_included": -1}, "parasite treatments included"),
        ({"dental_discount_percent": 101}, "dental discount percent"),
        (
            {
                "vaccinations_included": 0,
                "health_checks_included": 0,
                "parasite_treatments_included": 0,
                "dental_discount_percent": 0,
            },
            "at least one entitlement",
        ),
        ({"branch": "NOWHERE"}, "branch"),
    ],
)
def test_plan_validation(store: Store, overrides: dict[str, object], match: str) -> None:
    with pytest.raises((ValidationError, NotFoundError), match=match):
        plan(store, **overrides)


def test_plan_deactivate_activate(store: Store, clinic: dict[str, int]) -> None:
    plan(store)
    retired = set_health_plan_active(store, actor=ACTOR, plan_id=1, active=False)
    assert retired["active"] is False
    assert list_health_plans(store, active_only=True) == []
    with pytest.raises(InvalidStateError, match="already inactive"):
        set_health_plan_active(store, actor=ACTOR, plan_id=1, active=False)
    with pytest.raises(InvalidStateError, match="inactive"):
        enrol(store, clinic)
    restored = set_health_plan_active(store, actor=ACTOR, plan_id=1, active=True)
    assert restored["active"] is True
    with pytest.raises(InvalidStateError, match="already active"):
        set_health_plan_active(store, actor=ACTOR, plan_id=1, active=True)


def test_enrolment_schedule_snapshot_and_key_pin(store: Store, clinic: dict[str, int]) -> None:
    plan(store)
    row = enrol(store, clinic, started_on="2026-01-31", payment_method_note="card on file")
    assert set(row) == set(PlanEnrolment.__annotations__)
    assert row["status"] == "active" and row["stored_status"] == "active"
    assert row["ends_on"] == "2027-01-30" and row["branch_code"] == "MAIN"
    assert row["owner_name"] == "Ada Lovelace" and row["plan_code"] == "WELL12"
    assert row["payments_total"] == "300.00" and row["outstanding"] == "300.00"
    assert row["paid_to_date"] == "0.00" and row["settlement_variance"] == "0.00"
    payments = list_plan_payments(store, enrolment_id=1)
    assert len(payments) == 12
    assert set(payments[0]) == set(PlanPayment.__annotations__)
    # Anchored on the 31st: February clamps, March returns to the 31st.
    assert [p["due_on"] for p in payments[:4]] == [
        "2026-01-31",
        "2026-02-28",
        "2026-03-31",
        "2026-04-30",
    ]
    assert all(p["amount"] == "25.00" for p in payments)
    assert get_plan_enrolment(store, 1)["payment_method_note"] == "card on file"
    assert [e["id"] for e in list_plan_enrolments(store, animal_id=clinic["animal_id"])] == [1]
    assert [e["id"] for e in list_plan_enrolments(store, status="active")] == [1]
    assert list_plan_enrolments(store, status="cancelled") == []
    with pytest.raises(ValidationError, match="status must be one of"):
        list_plan_enrolments(store, status="bogus")
    with pytest.raises(NotFoundError, match="plan enrolment 99"):
        get_plan_enrolment(store, 99)


def test_one_open_enrolment_and_completed_sweep(store: Store, clinic: dict[str, int]) -> None:
    plan(store, term_months=6)
    enrol(store, clinic, started_on="2026-01-01")
    with pytest.raises(ConflictError, match="already has an open"):
        enrol(store, clinic, started_on="2026-03-01")
    # The first term ended 2026-06-30; re-enrolling after it sweeps
    # the old row to completed and audits the sweep.
    second = enrol(store, clinic, started_on="2026-07-01")
    assert second["id"] == 2 and second["status"] == "active"
    first = get_plan_enrolment(store, 1)
    assert first["status"] == "completed" and first["stored_status"] == "completed"
    audit = store.connection.execute(
        "SELECT action FROM audit_log WHERE entity = 'plan_enrolment' ORDER BY id"
    ).fetchall()
    assert [row[0] for row in audit] == ["create", "complete", "create"]
    # A different animal is unaffected by the first animal's plan.
    other = create_second_animal(store, clinic)
    enrol(store, clinic, animal_id=other["id"], started_on="2026-07-01")


def test_enrolment_guards(store: Store, clinic: dict[str, int]) -> None:
    plan(store)
    with pytest.raises(ValidationError, match="animal id"):
        enrol(store, clinic, animal_id=0)
    with pytest.raises(ValidationError, match="plan id"):
        enrol(store, clinic, plan_id=-1)
    with pytest.raises(NotFoundError, match="animal 99"):
        enrol(store, clinic, animal_id=99)
    with pytest.raises(NotFoundError, match="health plan 99"):
        enrol(store, clinic, plan_id=99)
    with pytest.raises(ValidationError, match="future"):
        enrol(store, clinic, started_on="2999-01-01")
    # A branch plan enrols at its own branch only.
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    plan(store, code="NORTH6", name="North 6", branch="NORTH", term_months=6)
    with pytest.raises(ValidationError, match="sold at branch NORTH only"):
        enrol(store, clinic, plan_id=2, branch="MAIN")
    north = enrol(store, clinic, plan_id=2)
    assert north["branch_code"] == "NORTH"
    # A network-wide plan can enrol at a named branch.
    other = create_second_animal(store, clinic)
    at_north = enrol(store, clinic, animal_id=other["id"], branch="NORTH")
    assert at_north["branch_code"] == "NORTH"


def test_deceased_animal_cannot_enrol(store: Store, clinic: dict[str, int]) -> None:
    plan(store)
    record_death(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        manner="natural",
        died_at="2026-05-01T09:00:00Z",
        recorded_by=clinic["veterinarian_id"],
    )
    with pytest.raises(InvalidStateError, match="deceased"):
        enrol(store, clinic)


def test_pause_resume_and_entitlement_freeze(store: Store, clinic: dict[str, int]) -> None:
    plan(store)
    enrol(store, clinic)
    paused = change_plan_enrolment_status(store, actor=ACTOR, enrolment_id=1, new_status="paused")
    assert paused["status"] == "paused"
    with pytest.raises(InvalidStateError, match="already paused"):
        change_plan_enrolment_status(store, actor=ACTOR, enrolment_id=1, new_status="paused")
    with pytest.raises(InvalidStateError, match="frozen"):
        record_entitlement_usage(
            store,
            actor=ACTOR,
            enrolment_id=1,
            entitlement_type="vaccination",
            used_on="2026-06-15",
        )
    resumed = change_plan_enrolment_status(store, actor=ACTOR, enrolment_id=1, new_status="active")
    assert resumed["status"] == "active"
    with pytest.raises(ValidationError, match="status must be one of"):
        change_plan_enrolment_status(store, actor=ACTOR, enrolment_id=1, new_status="cancelled")


def test_cancel_settlement_variance(store: Store, clinic: dict[str, int]) -> None:
    plan(store)
    enrol(store, clinic)
    payments = list_plan_payments(store, enrolment_id=1)
    for payment in payments[:3]:
        record_plan_payment(store, actor=ACTOR, payment_id=payment["id"], paid_on=payment["due_on"])
    record_entitlement_usage(
        store,
        actor=ACTOR,
        enrolment_id=1,
        entitlement_type="vaccination",
        used_on="2026-06-15",
        value="40.00",
        linked_record_reference="vaccination:1",
    )
    record_entitlement_usage(
        store,
        actor=ACTOR,
        enrolment_id=1,
        entitlement_type="health_check",
        used_on="2026-07-15",
        value="55.00",
    )
    with pytest.raises(ValidationError, match="cancel reason"):
        cancel_plan_enrolment(
            store, actor=ACTOR, enrolment_id=1, reason=" ", settlement_note="refund"
        )
    with pytest.raises(ValidationError, match="settlement note"):
        cancel_plan_enrolment(
            store, actor=ACTOR, enrolment_id=1, reason="moved", settlement_note=""
        )
    with pytest.raises(ValidationError, match="before the enrolment started"):
        cancel_plan_enrolment(
            store,
            actor=ACTOR,
            enrolment_id=1,
            reason="moved",
            settlement_note="refund",
            cancelled_on="2026-05-01",
        )
    cancelled = cancel_plan_enrolment(
        store,
        actor=ACTOR,
        enrolment_id=1,
        reason="moved away",
        settlement_note="refund the 20.00 variance",
        cancelled_on="2026-08-20",
    )
    assert cancelled["status"] == "cancelled"
    assert cancelled["paid_to_date"] == "75.00" and cancelled["value_used"] == "95.00"
    assert cancelled["settlement_variance"] == "-20.00"
    assert cancelled["cancel_reason"] == "moved away"
    # Cancelled is final for every other move.
    with pytest.raises(InvalidStateError, match="cannot be cancelled"):
        cancel_plan_enrolment(
            store, actor=ACTOR, enrolment_id=1, reason="again", settlement_note="none"
        )
    with pytest.raises(InvalidStateError, match="cannot be paused"):
        change_plan_enrolment_status(store, actor=ACTOR, enrolment_id=1, new_status="paused")
    with pytest.raises(InvalidStateError, match="cannot consume"):
        record_entitlement_usage(
            store,
            actor=ACTOR,
            enrolment_id=1,
            entitlement_type="vaccination",
            used_on="2026-08-21",
        )
    # The animal may enrol again after a cancellation.
    enrol(store, clinic, started_on="2026-09-01")


def test_completed_enrolment_is_final(store: Store, clinic: dict[str, int]) -> None:
    plan(store, term_months=3)
    enrol(store, clinic, started_on="2025-01-01")
    row = get_plan_enrolment(store, 1)
    assert row["status"] == "completed" and row["stored_status"] == "active"
    with pytest.raises(InvalidStateError, match="completed on 2025-03-31"):
        change_plan_enrolment_status(store, actor=ACTOR, enrolment_id=1, new_status="paused")
    with pytest.raises(InvalidStateError, match="before the cancellation date"):
        cancel_plan_enrolment(
            store,
            actor=ACTOR,
            enrolment_id=1,
            reason="late",
            settlement_note="none",
            cancelled_on="2025-06-01",
        )
    # A backdated cancellation inside the term is an honest correction.
    cancelled = cancel_plan_enrolment(
        store,
        actor=ACTOR,
        enrolment_id=1,
        reason="recorded late",
        settlement_note="no refund due",
        cancelled_on="2025-02-01",
    )
    assert cancelled["status"] == "cancelled"


def test_payments_pay_arrears_and_statuses(store: Store, clinic: dict[str, int]) -> None:
    plan(store)
    enrol(store, clinic)
    payments = list_plan_payments(store, enrolment_id=1)
    paid = record_plan_payment(
        store,
        actor=ACTOR,
        payment_id=payments[0]["id"],
        paid_on="2026-06-01",
        payment_method="direct debit",
        reference="DD-1",
    )
    assert paid["status"] == "paid" and paid["recorded_by"] == ACTOR
    assert get_plan_payment(store, payments[0]["id"])["reference"] == "DD-1"
    with pytest.raises(InvalidStateError, match="already paid"):
        record_plan_payment(store, actor=ACTOR, payment_id=payments[0]["id"])
    with pytest.raises(ValidationError, match="before the enrolment started"):
        record_plan_payment(store, actor=ACTOR, payment_id=payments[1]["id"], paid_on="2026-05-01")
    with pytest.raises(ValidationError, match="payment method"):
        record_plan_payment(store, actor=ACTOR, payment_id=payments[1]["id"], payment_method=" ")
    with pytest.raises(NotFoundError, match="plan payment 99"):
        get_plan_payment(store, 99)
    arrears = plan_arrears(store, as_of="2026-09-15")
    assert [a["sequence"] for a in arrears] == [2, 3, 4]
    assert set(arrears[0]) == set(ArrearsPayment.__annotations__)
    assert arrears[0]["days_overdue"] == 76 and arrears[0]["status"] == "overdue"
    assert plan_arrears(store, as_of="2026-07-01") == []
    assert [p["id"] for p in list_plan_payments(store, status="paid")] == [payments[0]["id"]]
    with pytest.raises(ValidationError, match="status must be one of"):
        list_plan_payments(store, status="bogus")
    # A cancelled enrolment's schedule is settled, not arrears.
    cancel_plan_enrolment(
        store,
        actor=ACTOR,
        enrolment_id=1,
        reason="moved",
        settlement_note="write off",
        cancelled_on="2026-09-15",
    )
    assert plan_arrears(store, as_of="2026-09-15") == []


def test_entitlement_counts_per_term_year(store: Store, clinic: dict[str, int]) -> None:
    plan(store, term_months=24, vaccinations_included=1)
    enrol(store, clinic, started_on="2025-06-01")
    first = record_entitlement_usage(
        store,
        actor=ACTOR,
        enrolment_id=1,
        entitlement_type="vaccination",
        used_on="2025-07-01",
        value="40.00",
    )
    assert set(first) == set(EntitlementUsage.__annotations__)
    assert get_entitlement_usage(store, first["id"])["value"] == "40.00"
    with pytest.raises(InvalidStateError, match="used all 1 vaccination"):
        record_entitlement_usage(
            store,
            actor=ACTOR,
            enrolment_id=1,
            entitlement_type="vaccination",
            used_on="2026-05-31",
        )
    # The second term year renews the allowance.
    record_entitlement_usage(
        store,
        actor=ACTOR,
        enrolment_id=1,
        entitlement_type="vaccination",
        used_on="2026-06-01",
        value="40.00",
    )
    balance = entitlement_balance(store, enrolment_id=1, as_of="2026-06-15")
    assert set(balance[0]) == set(EntitlementBalance.__annotations__)
    vaccination = balance[0]
    assert vaccination["included"] == 1 and vaccination["used"] == 1
    assert vaccination["remaining"] == 0
    assert vaccination["window_start_on"] == "2026-06-01"
    assert vaccination["window_end_on"] == "2027-05-31"
    assert [u["used_on"] for u in list_entitlement_usage(store, enrolment_id=1)] == [
        "2026-06-01",
        "2025-07-01",
    ]
    assert len(list_entitlement_usage(store, entitlement_type="vaccination")) == 2
    with pytest.raises(ValidationError, match="entitlement type"):
        list_entitlement_usage(store, entitlement_type="dental")


def test_entitlement_guards(store: Store, clinic: dict[str, int]) -> None:
    plan(store, parasite_treatments_included=0)
    enrol(store, clinic)
    with pytest.raises(InvalidStateError, match="includes no parasite_treatment"):
        record_entitlement_usage(
            store,
            actor=ACTOR,
            enrolment_id=1,
            entitlement_type="parasite_treatment",
            used_on="2026-06-15",
        )
    with pytest.raises(ValidationError, match="inside the enrolment term"):
        record_entitlement_usage(
            store,
            actor=ACTOR,
            enrolment_id=1,
            entitlement_type="vaccination",
            used_on="2026-05-01",
        )
    # After the term end is refused too, on an enrolment whose
    # term has already finished.
    other = create_second_animal(store, clinic)
    enrol(store, clinic, animal_id=other["id"], started_on="2025-06-01")
    with pytest.raises(ValidationError, match="inside the enrolment term"):
        record_entitlement_usage(
            store,
            actor=ACTOR,
            enrolment_id=2,
            entitlement_type="vaccination",
            used_on="2026-06-15",
        )
    with pytest.raises(ValidationError, match="must not be negative"):
        record_entitlement_usage(
            store,
            actor=ACTOR,
            enrolment_id=1,
            entitlement_type="vaccination",
            used_on="2026-06-15",
            value="-1.00",
        )
    with pytest.raises(NotFoundError, match="entitlement usage 99"):
        get_entitlement_usage(store, 99)
    # Balance outside the term clamps to the nearest term year.
    before = entitlement_balance(store, enrolment_id=1, as_of="2026-01-01")
    assert before[0]["window_start_on"] == "2026-06-01"


def test_summaries_zero_rows_and_money(store: Store, clinic: dict[str, int]) -> None:
    plan(store)
    plan(store, code="EMPTY", name="Nobody bought this", term_months=6)
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    enrol(store, clinic)
    payments = list_plan_payments(store, enrolment_id=1)
    record_plan_payment(store, actor=ACTOR, payment_id=payments[0]["id"], paid_on="2026-06-01")
    record_entitlement_usage(
        store,
        actor=ACTOR,
        enrolment_id=1,
        entitlement_type="health_check",
        used_on="2026-06-15",
        value="55.00",
    )
    summary = health_plan_summary(store, as_of="2026-09-15")
    assert [row["plan_code"] for row in summary] == ["EMPTY", "WELL12"]
    assert set(summary[0]) == set(HealthPlanSummary.__annotations__)
    empty, well = summary
    assert empty["enrolments"] == 0 and empty["due"] == "0.00" and empty["animals"] == 0
    assert well["enrolments"] == 1 and well["active_enrolments"] == 1
    assert well["due"] == "300.00" and well["collected"] == "25.00"
    assert well["arrears"] == "75.00" and well["arrears_payments"] == 3
    assert well["usage_records"] == 1
    # Branch filter: NORTH sees the network plans with zero enrolments.
    north = health_plan_summary(store, as_of="2026-09-15", branch="NORTH")
    assert all(row["enrolments"] == 0 for row in north)
    branches = branch_plan_summary(store, as_of="2026-09-15")
    assert [row["branch_code"] for row in branches] == ["MAIN", "NORTH"]
    assert set(branches[0]) == set(BranchPlanSummary.__annotations__)
    assert branches[0]["enrolments"] == 1 and branches[1]["enrolments"] == 0
    # After the term, the enrolment counts as completed.
    later = health_plan_summary(store, as_of="2027-06-15")
    assert later[1]["completed_enrolments"] == 1 and later[1]["active_enrolments"] == 0
    assert later[1]["arrears"] == "0.00" or later[1]["arrears_payments"] == 11


def test_renewal_due_and_revenue(store: Store, clinic: dict[str, int]) -> None:
    plan(store, term_months=6)
    enrol(store, clinic, started_on="2026-01-01")
    other = create_second_animal(store, clinic)
    enrol(store, clinic, animal_id=other["id"], started_on="2026-06-01")
    due = renewal_due(store, within_days=30, as_of="2026-06-15")
    assert [row["id"] for row in due] == [1]
    assert set(due[0]) == set(RenewalDueEnrolment.__annotations__)
    assert due[0]["days_until_end"] == 15
    # The backlog stays listed after the term ends, negative days.
    backlog = renewal_due(store, within_days=0, as_of="2026-08-01")
    assert [(row["id"], row["days_until_end"]) for row in backlog] == [(1, -32)]
    with pytest.raises(ValidationError, match="within days"):
        renewal_due(store, within_days=-1)
    payments = list_plan_payments(store, enrolment_id=1)
    record_plan_payment(store, actor=ACTOR, payment_id=payments[0]["id"], paid_on="2026-01-05")
    revenue = plan_revenue(store, from_date="2026-01-01", to_date="2026-06-30")
    assert set(revenue[0]) == set(PlanRevenueRow.__annotations__)
    main = revenue[0]
    assert main["from"] == "2026-01-01" and main["enrolments_started"] == 2
    assert main["payments_due"] == 7 and main["due"] == "175.00"
    assert main["payments_collected"] == 1 and main["collected"] == "25.00"
    with pytest.raises(ValidationError, match="to date"):
        plan_revenue(store, from_date="2026-06-30", to_date="2026-01-01")
    with pytest.raises(ValidationError, match="366 days"):
        plan_revenue(store, from_date="2025-01-01", to_date="2026-12-31")


def test_quality_checks(store: Store, clinic: dict[str, int]) -> None:
    plan(store, vaccinations_included=1)
    enrol(store, clinic, started_on="2026-03-01")
    record_plan_payment(store, actor=ACTOR, payment_id=1, paid_on="2026-03-01")
    # Due 2026-04-01 unpaid: exactly 30 days at 2026-05-01 is not
    # flagged, 31 days is.
    findings = quality_findings(
        store, "health_plan_arrears_over_30_days", as_of="2026-05-01T12:00:00Z"
    )
    assert findings == []
    findings = quality_findings(
        store, "health_plan_arrears_over_30_days", as_of="2026-05-02T12:00:00Z"
    )
    assert len(findings) == 1 and "WELL12" in str(findings[0]["detail"])
    # Overuse cannot be recorded through the domain; write it raw.
    record_entitlement_usage(
        store,
        actor=ACTOR,
        enrolment_id=1,
        entitlement_type="vaccination",
        used_on="2026-03-15",
        value="40.00",
    )
    assert quality_findings(store, "health_plan_entitlement_overuse") == []
    raw_sql(
        store,
        "INSERT INTO plan_entitlement_usage (enrolment_id, entitlement_type,"
        " used_on, value_cents, created_by, created_at)"
        " VALUES (1, 'vaccination', '2026-04-15', 4000, 'raw', '2026-04-15T00:00:00Z')",
    )
    findings = quality_findings(store, "health_plan_entitlement_overuse")
    assert len(findings) == 1 and "only 1 included" in str(findings[0]["detail"])
    # Death of an enrolled animal is flagged until cancelled.
    assert quality_findings(store, "health_plan_deceased_enrolled") == []
    record_death(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        manner="natural",
        died_at="2026-05-20T09:00:00Z",
        recorded_by=clinic["veterinarian_id"],
    )
    findings = quality_findings(
        store, "health_plan_deceased_enrolled", as_of="2026-06-01T12:00:00Z"
    )
    assert len(findings) == 1 and "deceased" in str(findings[0]["detail"])
    cancel_plan_enrolment(
        store,
        actor=ACTOR,
        enrolment_id=1,
        reason="animal died",
        settlement_note="refund balance",
        cancelled_on="2026-05-21",
    )
    assert (
        quality_findings(store, "health_plan_deceased_enrolled", as_of="2026-06-01T12:00:00Z") == []
    )


def test_strict_mode_permissions(store: Store, clinic: dict[str, int]) -> None:
    create_actor(store, actor=ACTOR, name="boss", role="admin")
    create_actor(store, actor=ACTOR, name="mgr", role="manager")
    create_actor(store, actor=ACTOR, name="till", role="cashier")
    create_actor(store, actor=ACTOR, name="grace", role="veterinarian")
    set_strict_actor(store, actor="boss", enabled=True)
    with pytest.raises(PermissionDeniedError, match="cannot run 'health-plan add'"):
        authorize(store, actor="grace", command="health-plan", action="add")
    authorize(store, actor="mgr", command="health-plan", action="add")
    authorize(store, actor="grace", command="plan-enrolment", action="add")
    authorize(store, actor="grace", command="plan-enrolment", action="use")
    with pytest.raises(PermissionDeniedError, match="cannot run 'plan-enrolment cancel'"):
        authorize(store, actor="grace", command="plan-enrolment", action="cancel")
    authorize(store, actor="till", command="plan-payment", action="pay")
    with pytest.raises(PermissionDeniedError, match="cannot run 'plan-payment pay'"):
        authorize(store, actor="grace", command="plan-payment", action="pay")
    authorize(store, actor="grace", command="plan-enrolment", action="arrears")


def test_cli_end_to_end(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = seeded_cli_db(tmp_path)
    created = ok_json_as(
        db,
        "manager",
        capsys,
        "health-plan",
        "add",
        "--code",
        "WELL12",
        "--name",
        "Wellness 12",
        "--monthly-price",
        "25.00",
        "--term-months",
        "12",
        "--vaccinations",
        "2",
        "--health-checks",
        "2",
        "--parasite-treatments",
        "4",
        "--dental-discount-percent",
        "10",
    )
    assert isinstance(created, dict) and created["code"] == "WELL12"
    enrolled = ok_json_as(
        db,
        ACTOR,
        capsys,
        "plan-enrolment",
        "add",
        "--animal-id",
        "1",
        "--plan-id",
        "1",
        "--started-on",
        "2026-06-01",
    )
    assert isinstance(enrolled, dict) and enrolled["ends_on"] == "2027-05-31"
    ok_json_as(db, "cashier", capsys, "plan-payment", "pay", "1", "--paid-on", "2026-06-01")
    ok_json_as(
        db,
        ACTOR,
        capsys,
        "plan-enrolment",
        "use",
        "1",
        "--type",
        "vaccination",
        "--used-on",
        "2026-06-15",
        "--value",
        "40.00",
        "--linked-record-reference",
        "vaccination:1",
    )
    arrears = ok_json_as(db, ACTOR, capsys, "plan-enrolment", "arrears", "--as-of", "2026-09-15")
    assert isinstance(arrears, list) and len(arrears) == 3
    balance = ok_json_as(db, ACTOR, capsys, "plan-enrolment", "entitlements", "1")
    assert isinstance(balance, list) and balance[0]["remaining"] == 1
    # Exit codes: conflict is 1, unusable input is 2.
    code, err = err_cli_as(
        db,
        ACTOR,
        capsys,
        "plan-enrolment",
        "add",
        "--animal-id",
        "1",
        "--plan-id",
        "1",
        "--started-on",
        "2026-07-01",
    )
    assert code == 1 and "conflict" in err
    code, err = err_cli_as(
        db,
        "manager",
        capsys,
        "health-plan",
        "add",
        "--code",
        "BAD",
        "--name",
        "Bad",
        "--monthly-price",
        "25.005",
        "--term-months",
        "12",
        "--vaccinations",
        "1",
    )
    assert code == 2 and "validation_error" in err
    code, _err = err_cli_as(db, ACTOR, capsys, "plan-enrolment", "show", "99")
    assert code == 1


def test_export_health_and_migration_42(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    plan(store)
    enrol(store, clinic)
    record_entitlement_usage(
        store,
        actor=ACTOR,
        enrolment_id=1,
        entitlement_type="vaccination",
        used_on="2026-06-15",
        value="40.00",
    )
    assert store.schema_version == 42
    health = health_report(store)
    assert health["status"] == "ok"
    assert health["counts"]["health_plans"] == 1
    assert health["counts"]["plan_enrolments"] == 1
    assert health["counts"]["plan_payments"] == 12
    assert health["counts"]["plan_entitlement_usage"] == 1
    for entity in ("health_plans", "plan_enrolments", "plan_entitlement_usage"):
        assert_export_only(store, tmp_path, (entity,))
    path = tmp_path / "old.db"
    seed_legacy_owner(database_at_schema(path, 41))
    with Store(path) as upgraded:
        assert upgraded.schema_version == 42
        assert {
            "health_plans",
            "plan_enrolments",
            "plan_payments",
            "plan_entitlement_usage",
        } <= table_names(upgraded)
        # CHECKs mirror the domain rules even for raw writes.
        with pytest.raises(Exception, match="CHECK"):
            raw_sql(
                upgraded,
                "INSERT INTO health_plans (code, name, monthly_price_cents,"
                " term_months, created_by, created_at)"
                " VALUES ('X', 'X', 100, 12, 'raw', '2026-01-01T00:00:00Z')",
            )
        with pytest.raises(Exception, match="CHECK"):
            raw_sql(
                upgraded,
                "INSERT INTO plan_enrolments (animal_id, plan_id, branch_id,"
                " started_on, ends_on, monthly_price_cents, status,"
                " created_by, created_at) VALUES (1, 1, 1, '2026-01-01',"
                " '2026-12-31', 100, 'cancelled', 'raw', '2026-01-01T00:00:00Z')",
            )


def test_audit_trail(store: Store, clinic: dict[str, int]) -> None:
    plan(store)
    enrol(store, clinic)
    record_plan_payment(store, actor="till", payment_id=1, paid_on="2026-06-01")
    rows = store.connection.execute(
        "SELECT actor, action, entity FROM audit_log"
        " WHERE entity LIKE 'health_plan' OR entity LIKE 'plan_%' ORDER BY id"
    ).fetchall()
    assert [(row[0], row[1], row[2]) for row in rows] == [
        (ACTOR, "create", "health_plan"),
        (ACTOR, "create", "plan_enrolment"),
        ("till", "pay", "plan_payment"),
    ]
