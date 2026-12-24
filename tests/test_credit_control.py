"""Client credit control, aged debt, chases and payment plans."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pawkeeper.billing import add_invoice_line, create_invoice, issue_invoice
from pawkeeper.branches import create_branch
from pawkeeper.credit_control import (
    change_credit_status,
    get_credit_account,
    list_credit_accounts,
    over_limit_accounts,
    set_credit_account,
)
from pawkeeper.debt_chases import due_debt_chases, list_debt_chases, record_debt_chase
from pawkeeper.debt_reporting import aged_debt, branch_debt_summary, list_aged_debt
from pawkeeper.errors import InvalidStateError, NotFoundError, ValidationError
from pawkeeper.health import health_report
from pawkeeper.payment_plans import (
    cancel_payment_plan,
    create_payment_plan,
    get_payment_plan,
    list_instalments,
    list_payment_plans,
    pay_instalment,
)
from pawkeeper.payments import record_payment
from pawkeeper.registry import create_owner, create_room, create_staff
from pawkeeper.results_credit import (
    AgedDebt,
    BranchDebt,
    CreditAccount,
    DebtChase,
    PaymentPlan,
    PaymentPlanInstalment,
)
from pawkeeper.scheduling import book_appointment
from pawkeeper.store import Store
from tests.conftest import (
    ACTOR,
    assert_export_only,
    database_at_schema,
    err_cli_as,
    issued_invoice,
    ok_cli_as,
    ok_json_as,
    quality_findings,
    raw_sql,
    run_cli_as,
    seed_legacy_owner,
    seeded_cli_db,
    table_names,
)

MANAGER = "manager"


def debt_invoice(store: Store, owner_id: int, amount: str, *, issued_at: str | None = None) -> int:
    """An issued invoice, backdated raw when ageing needs an old one."""
    invoice_id = issued_invoice(store, owner_id, [("Consult", amount)])
    if issued_at is not None:
        raw_sql(store, "UPDATE invoices SET issued_at = ? WHERE id = ?", (issued_at, invoice_id))
    return invoice_id


def second_owner(store: Store) -> int:
    return create_owner(store, actor=ACTOR, full_name="Grace Hopper", email="grace@example.com")[
        "id"
    ]


def account(store: Store, owner_id: int, **kw: Any) -> dict[str, Any]:
    values = {"owner_id": owner_id, "credit_limit": "100.00", "terms_days": 30}
    return dict(set_credit_account(store, actor=MANAGER, **{**values, **kw}))


def chase(store: Store, owner_id: int, stage: str, **kw: Any) -> dict[str, Any]:
    values = {
        "owner_id": owner_id,
        "channel": "email",
        "stage": stage,
        "outcome": "statement sent",
        "chased_at": "2026-02-01T09:00:00Z",
    }
    return dict(record_debt_chase(store, actor=ACTOR, **{**values, **kw}))


def plan(store: Store, owner_id: int, **kw: Any) -> dict[str, Any]:
    values = {
        "owner_id": owner_id,
        "instalments": 3,
        "frequency": "monthly",
        "started_on": "2026-01-31",
    }
    return dict(create_payment_plan(store, actor="cashier", **{**values, **kw}))


def test_credit_account_lifecycle_and_limits(store: Store, clinic: dict[str, int]) -> None:
    owner_id = clinic["owner_id"]
    debt_invoice(store, owner_id, "120.00")
    created = account(store, owner_id)
    assert set(created) == set(CreditAccount.__annotations__)
    assert created["debt"] == "120.00" and created["available"] == "-20.00"
    assert created["over_limit"] is True and created["status"] == "active"
    assert [row["owner_id"] for row in over_limit_accounts(store)] == [owner_id]
    revised = account(store, owner_id, credit_limit="200.00", terms_days=14)
    assert revised["id"] == created["id"] and revised["over_limit"] is False
    assert over_limit_accounts(store) == []
    assert [row["id"] for row in list_credit_accounts(store, status="active")] == [created["id"]]
    assert list_credit_accounts(store, status="on_hold") == []
    with pytest.raises(ValidationError, match="hold reason"):
        change_credit_status(store, actor=MANAGER, owner_id=owner_id, new_status="on_hold")
    with pytest.raises(InvalidStateError, match="cannot become active"):
        change_credit_status(store, actor=MANAGER, owner_id=owner_id, new_status="active")
    with pytest.raises(InvalidStateError, match="still owes"):
        change_credit_status(store, actor=MANAGER, owner_id=owner_id, new_status="closed")
    held = change_credit_status(
        store, actor=MANAGER, owner_id=owner_id, new_status="on_hold", reason="missed payments"
    )
    assert held["status"] == "on_hold" and held["hold_reason"] == "missed payments"
    released = change_credit_status(store, actor=MANAGER, owner_id=owner_id, new_status="active")
    assert released["hold_reason"] is None
    record_payment(
        store, actor="cashier", invoice_id=1, amount="120.00", method="card", reference="p1"
    )
    assert get_credit_account(store, owner_id)["debt_cents"] == 0
    closed = change_credit_status(store, actor=MANAGER, owner_id=owner_id, new_status="closed")
    assert closed["status"] == "closed"
    with pytest.raises(InvalidStateError, match="is closed"):
        account(store, owner_id)
    with pytest.raises(InvalidStateError, match="cannot become on_hold"):
        change_credit_status(
            store, actor=MANAGER, owner_id=owner_id, new_status="on_hold", reason="again"
        )
    with pytest.raises(NotFoundError, match="no credit account"):
        get_credit_account(store, second_owner(store))
    with pytest.raises(ValidationError, match="credit limit"):
        account(store, owner_id, credit_limit="-1.00")
    with pytest.raises(ValidationError, match="terms days"):
        account(store, owner_id, terms_days=366)
    with pytest.raises(ValidationError, match="credit limit must be at most"):
        account(store, owner_id, credit_limit="1000000.01")
    with pytest.raises(ValidationError, match="only a hold takes a reason"):
        change_credit_status(
            store, actor=MANAGER, owner_id=owner_id, new_status="active", reason="why"
        )
    with pytest.raises(ValidationError, match="owner id must be a positive id"):
        get_credit_account(store, 0)
    with pytest.raises(ValidationError, match="status must be one of"):
        list_credit_accounts(store, status="frozen")
    audits = store.connection.execute(
        "SELECT action FROM audit_log WHERE entity = 'credit_account' ORDER BY id"
    ).fetchall()
    assert [row[0] for row in audits] == ["create", "update", "status", "hold", "status", "status"]


def test_aged_debt_buckets_and_listing(store: Store, clinic: dict[str, int]) -> None:
    owner_id = clinic["owner_id"]
    account(store, owner_id, credit_limit="1000.00", terms_days=30)
    # Due dates at terms 30, judged 2026-06-01: current, 15, 45, 75, 120 days past.
    for issued, amount in (
        ("2026-05-02T09:00:00Z", "10.00"),
        ("2026-04-17T09:00:00Z", "20.00"),
        ("2026-03-18T09:00:00Z", "30.00"),
        ("2026-02-16T09:00:00Z", "40.00"),
        ("2026-01-02T09:00:00Z", "50.00"),
    ):
        debt_invoice(store, owner_id, amount, issued_at=issued)
    aged = aged_debt(store, owner_id=owner_id, as_of="2026-06-01")
    assert set(aged) == set(AgedDebt.__annotations__)
    assert (aged["current"], aged["bucket_1_30"], aged["bucket_31_60"]) == (
        "10.00",
        "20.00",
        "30.00",
    )
    assert (aged["bucket_61_90"], aged["bucket_90_plus"], aged["total"]) == (
        "40.00",
        "50.00",
        "150.00",
    )
    assert aged["invoice_count"] == 5 and aged["terms_days"] == 30
    other = second_owner(store)
    debt_invoice(store, other, "5.00", issued_at="2026-05-02T09:00:00Z")
    listing = list_aged_debt(store, as_of="2026-06-01")
    assert [row["owner_id"] for row in listing] == [owner_id, other]
    assert listing[1]["terms_days"] == 30  # no account: the default terms
    empty = aged_debt(store, owner_id=other, as_of="2026-01-01")
    assert empty["total_cents"] == 500 and empty["current_cents"] == 500
    with pytest.raises(NotFoundError, match="owner 999 does not exist"):
        aged_debt(store, owner_id=999, as_of="2026-06-01")
    with pytest.raises(ValidationError, match="as of"):
        aged_debt(store, owner_id=owner_id, as_of="June")
    with pytest.raises(ValidationError, match="limit must be positive"):
        list_aged_debt(store, limit=0)


def test_branch_debt_summary_zero_rows_and_anchor(store: Store, clinic: dict[str, int]) -> None:
    owner_id = clinic["owner_id"]
    debt_invoice(store, owner_id, "80.00", issued_at="2026-05-02T09:00:00Z")
    create_branch(store, actor=ACTOR, code="NORTH", name="North branch")
    summary = branch_debt_summary(store, as_of="2026-06-01")
    assert set(summary[0]) == set(BranchDebt.__annotations__)
    by_code = {row["branch_code"]: row for row in summary}
    assert by_code["MAIN"]["total"] == "80.00" and by_code["MAIN"]["client_count"] == 1
    assert by_code["NORTH"]["total_cents"] == 0 and by_code["NORTH"]["invoice_count"] == 0
    assert [row["branch_code"] for row in branch_debt_summary(store, branch="NORTH")] == ["NORTH"]
    # An appointment-anchored invoice belongs to the room's branch.
    vet = create_staff(
        store,
        actor=ACTOR,
        full_name="North Vet",
        role="veterinarian",
        email="north@example.com",
        branch="NORTH",
    )
    room = create_room(store, actor=ACTOR, name="North Consult", kind="consult", branch="NORTH")
    appointment = book_appointment(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=vet["id"],
        room_id=room["id"],
        starts_at="2026-06-02T10:00:00Z",
        duration_minutes=30,
        reason="limp",
    )
    invoice = create_invoice(store, actor=ACTOR, appointment_id=int(appointment["id"]))
    add_invoice_line(
        store, actor=ACTOR, invoice_id=invoice["id"], description="Consult", unit_price="25.00"
    )
    issue_invoice(store, actor=MANAGER, invoice_id=invoice["id"])
    by_code = {row["branch_code"]: row for row in branch_debt_summary(store, as_of="2026-06-03")}
    assert by_code["NORTH"]["total"] == "25.00" and by_code["MAIN"]["total"] == "80.00"


def test_debt_chase_progression_and_due(store: Store, clinic: dict[str, int]) -> None:
    owner_id = clinic["owner_id"]
    with pytest.raises(InvalidStateError, match="no outstanding debt"):
        chase(store, owner_id, "reminder")
    debt_invoice(store, owner_id, "90.00")
    with pytest.raises(InvalidStateError, match="next stage .* is reminder"):
        chase(store, owner_id, "first_notice")
    with pytest.raises(ValidationError, match="override reason only"):
        chase(store, owner_id, "reminder", override_reason="manager said so")
    first = chase(store, owner_id, "reminder", next_action_on="2026-02-08")
    assert set(first) == set(DebtChase.__annotations__)
    with pytest.raises(InvalidStateError, match="next stage .* is first_notice"):
        chase(store, owner_id, "final_notice", chased_at="2026-02-08T09:00:00Z")
    with pytest.raises(InvalidStateError, match="override reason"):
        chase(store, owner_id, "referral", chased_at="2026-02-08T09:00:00Z")
    with pytest.raises(ValidationError, match="before the previous chase"):
        chase(store, owner_id, "reminder", chased_at="2026-01-01T09:00:00Z")
    with pytest.raises(ValidationError, match="next action on"):
        chase(
            store,
            owner_id,
            "first_notice",
            chased_at="2026-02-08T09:00:00Z",
            next_action_on="2026-02-01",
        )
    chase(store, owner_id, "first_notice", chased_at="2026-02-08T09:00:00Z")
    chase(
        store,
        owner_id,
        "final_notice",
        chased_at="2026-02-15T09:00:00Z",
        channel="letter",
        next_action_on="2026-02-22",
    )
    assert [row["id"] for row in due_debt_chases(store, as_of="2026-02-22")] == [3]
    assert due_debt_chases(store, as_of="2026-02-21") == []
    referral = chase(store, owner_id, "referral", chased_at="2026-02-22T09:00:00Z")
    assert referral["stage"] == "referral" and referral["override_reason"] is None
    assert [row["stage"] for row in list_debt_chases(store, owner_id=owner_id)] == [
        "reminder",
        "first_notice",
        "final_notice",
        "referral",
    ]
    # A manager override may refer a fresh client straight away.
    other = second_owner(store)
    debt_invoice(store, other, "40.00")
    overridden = chase(
        store,
        other,
        "referral",
        override_reason="client absconded",
        chased_at="2026-02-03T09:00:00Z",
    )
    assert overridden["override_reason"] == "client absconded"
    with pytest.raises(NotFoundError, match="owner 999 does not exist"):
        list_debt_chases(store, owner_id=999)
    with pytest.raises(ValidationError, match="channel must be one of"):
        chase(store, owner_id, "reminder", channel="pigeon", chased_at="2026-03-01T09:00:00Z")


def test_payment_plan_schedule_payments_and_completion(
    store: Store, clinic: dict[str, int]
) -> None:
    owner_id = clinic["owner_id"]
    with pytest.raises(InvalidStateError, match="no outstanding debt"):
        plan(store, owner_id)
    debt_invoice(store, owner_id, "100.01")
    created = plan(store, owner_id)
    assert set(created) == set(PaymentPlan.__annotations__)
    assert created["total"] == "100.01" and created["status"] == "active"
    schedule = list_instalments(store, plan_id=created["id"], as_of="2026-01-31")
    assert set(schedule[0]) == set(PaymentPlanInstalment.__annotations__)
    assert [row["amount_cents"] for row in schedule] == [3333, 3333, 3335]
    assert sum(row["amount_cents"] for row in schedule) == 10001
    assert [row["due_on"] for row in schedule] == ["2026-01-31", "2026-02-28", "2026-03-31"]
    with pytest.raises(InvalidStateError, match="already has open payment plan"):
        plan(store, owner_id)
    with pytest.raises(ValidationError, match="exceeds the instalment balance"):
        pay_instalment(
            store, actor="cashier", plan_id=1, sequence=1, amount="33.34", paid_on="2026-01-31"
        )
    with pytest.raises(ValidationError, match="before the plan starts"):
        pay_instalment(
            store, actor="cashier", plan_id=1, sequence=1, amount="1.00", paid_on="2026-01-30"
        )
    with pytest.raises(NotFoundError, match="no instalment 9"):
        pay_instalment(store, actor="cashier", plan_id=1, sequence=9, amount="1.00")
    partial = pay_instalment(
        store, actor="cashier", plan_id=1, sequence=1, amount="10.00", paid_on="2026-01-31"
    )
    assert partial["paid"] == "10.00" and partial["remaining"] == "90.01"
    first = list_instalments(store, plan_id=1, as_of="2026-01-31")[0]
    assert first["state"] == "partial" and first["paid_amount"] == "10.00"
    assert first["remaining"] == "23.33" and first["paid_on"] is None
    pay_instalment(
        store, actor="cashier", plan_id=1, sequence=1, amount="23.33", paid_on="2026-02-01"
    )
    with pytest.raises(InvalidStateError, match="already paid"):
        pay_instalment(store, actor="cashier", plan_id=1, sequence=1, amount="0.01")
    pay_instalment(
        store, actor="cashier", plan_id=1, sequence=2, amount="33.33", paid_on="2026-02-28"
    )
    completed = pay_instalment(
        store, actor="cashier", plan_id=1, sequence=3, amount="33.35", paid_on="2026-03-31"
    )
    assert completed["status"] == "completed" and completed["remaining_cents"] == 0
    assert completed["instalments_paid"] == 3 and completed["next_due_on"] is None
    assert get_payment_plan(store, 1, as_of="2027-01-01")["status"] == "completed"
    with pytest.raises(InvalidStateError, match="is completed"):
        pay_instalment(store, actor="cashier", plan_id=1, sequence=3, amount="0.01")
    with pytest.raises(NotFoundError, match="payment plan 99 does not exist"):
        get_payment_plan(store, 99)


def test_payment_plan_default_cancel_and_validation(store: Store, clinic: dict[str, int]) -> None:
    owner_id = clinic["owner_id"]
    debt_invoice(store, owner_id, "60.00")
    created = plan(store, owner_id, instalments=2, frequency="weekly", started_on="2026-01-05")
    assert [row["due_on"] for row in list_instalments(store, plan_id=1)] == [
        "2026-01-05",
        "2026-01-12",
    ]
    assert get_payment_plan(store, 1, as_of="2026-01-19")["status"] == "active"  # 14 days
    defaulted = get_payment_plan(store, 1, as_of="2026-01-20")
    assert defaulted["status"] == "defaulted" and defaulted["max_days_overdue"] == 15
    assert [
        row["id"] for row in list_payment_plans(store, status="defaulted", as_of="2026-01-20")
    ] == [1]
    assert list_payment_plans(store, owner_id=owner_id, status="active", as_of="2026-01-20") == []
    # An open plan blocks closing the credit account even once the
    # invoice itself is settled.
    account(store, owner_id)
    record_payment(
        store, actor="cashier", invoice_id=1, amount="60.00", method="card", reference="settle"
    )
    with pytest.raises(InvalidStateError, match="open payment plan"):
        change_credit_status(store, actor=MANAGER, owner_id=owner_id, new_status="closed")
    with pytest.raises(NotFoundError, match="owner 999 does not exist"):
        list_payment_plans(store, owner_id=999)
    # Paying the arrears cures the derived default.
    pay_instalment(
        store, actor="cashier", plan_id=1, sequence=1, amount="30.00", paid_on="2026-01-20"
    )
    assert get_payment_plan(store, 1, as_of="2026-01-20")["status"] == "active"
    cancelled = cancel_payment_plan(store, actor=MANAGER, plan_id=1, reason="client paid in full")
    assert cancelled["status"] == "cancelled" and cancelled["cancel_reason"]
    with pytest.raises(InvalidStateError, match="already cancelled"):
        cancel_payment_plan(store, actor=MANAGER, plan_id=1, reason="again")
    with pytest.raises(InvalidStateError, match="is cancelled"):
        pay_instalment(store, actor="cashier", plan_id=1, sequence=2, amount="30.00")
    assert created["id"] == 1
    other = second_owner(store)
    debt_invoice(store, other, "0.02")
    with pytest.raises(ValidationError, match="cannot spread"):
        plan(store, other, instalments=3)
    with pytest.raises(ValidationError, match="frequency must be one of"):
        plan(store, other, instalments=2, frequency="daily")
    with pytest.raises(ValidationError, match="instalments must be between"):
        plan(store, other, instalments=61)
    with pytest.raises(ValidationError, match="payment amount must be positive"):
        pay_instalment(store, actor="cashier", plan_id=1, sequence=2, amount="0.00")


def test_credit_quality_checks(store: Store, clinic: dict[str, int]) -> None:
    owner_id = clinic["owner_id"]
    account(store, owner_id, credit_limit="10.00", terms_days=30)
    debt_invoice(store, owner_id, "50.00", issued_at="2026-01-02T09:00:00Z")
    stale = quality_findings(store, "debt_90_plus_no_recent_chase")
    assert [row["entity_id"] for row in stale] == [owner_id]
    over = quality_findings(store, "credit_over_limit_active")
    assert [row["entity_id"] for row in over] == [1]
    chase(store, owner_id, "reminder", chased_at="2026-05-20T09:00:00Z")
    assert quality_findings(store, "debt_90_plus_no_recent_chase") == []
    plan(store, owner_id, instalments=2, frequency="weekly", started_on="2026-05-01")
    defaulted = quality_findings(store, "payment_plan_defaulted")
    assert [row["entity_id"] for row in defaulted] == [1]
    change_credit_status(
        store, actor=MANAGER, owner_id=owner_id, new_status="on_hold", reason="defaulted plan"
    )
    assert quality_findings(store, "credit_over_limit_active") == []  # held, not active
    debt_invoice(store, owner_id, "5.00")
    held = quality_findings(store, "credit_hold_invoice_issued", as_of="2027-01-01T00:00:00Z")
    assert [row["entity_id"] for row in held] == [2]


def test_credit_cli_end_to_end(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = seeded_cli_db(tmp_path)
    ok_cli_as(db, ACTOR, "invoice", "create", "--owner-id", "1")
    ok_cli_as(
        db, ACTOR, "invoice", "add-line", "1", "--description", "Consult", "--unit-price", "120.00"
    )
    ok_cli_as(db, MANAGER, "invoice", "issue", "1")
    ok_cli_as(
        db,
        MANAGER,
        "credit-account",
        "set",
        "--owner-id",
        "1",
        "--credit-limit",
        "100.00",
        "--terms-days",
        "14",
    )
    shown = ok_json_as(db, ACTOR, capsys, "credit-account", "show", "--owner-id", "1")
    assert isinstance(shown, dict) and shown["over_limit"] is True
    aged = ok_json_as(db, ACTOR, capsys, "debt", "aged", "--owner-id", "1")
    assert isinstance(aged, dict) and aged["total"] == "120.00"
    ok_cli_as(db, ACTOR, "debt", "list")
    ok_cli_as(db, ACTOR, "debt", "branch-summary")
    ok_cli_as(db, ACTOR, "credit-account", "list")
    ok_cli_as(db, ACTOR, "credit-account", "over-limit")
    ok_cli_as(
        db,
        ACTOR,
        "debt-chase",
        "record",
        "--owner-id",
        "1",
        "--channel",
        "phone",
        "--stage",
        "reminder",
        "--outcome",
        "promised Friday",
        "--next-action-on",
        "2027-01-08",
    )
    ok_cli_as(db, ACTOR, "debt-chase", "list", "--owner-id", "1")
    ok_cli_as(db, ACTOR, "debt-chase", "due", "--as-of", "2027-01-08")
    ok_cli_as(
        db,
        "cashier",
        "payment-plan",
        "create",
        "--owner-id",
        "1",
        "--instalments",
        "2",
        "--frequency",
        "weekly",
        "--started-on",
        "2026-01-05",
    )
    ok_cli_as(db, ACTOR, "payment-plan", "show", "1")
    ok_cli_as(db, ACTOR, "payment-plan", "list", "--owner-id", "1")
    ok_cli_as(db, ACTOR, "payment-plan", "instalments", "1")
    ok_cli_as(
        db,
        "cashier",
        "payment-plan",
        "pay",
        "1",
        "--sequence",
        "1",
        "--amount",
        "60.00",
        "--paid-on",
        "2026-01-05",
    )
    ok_cli_as(db, MANAGER, "credit-account", "hold", "--owner-id", "1", "--reason", "arrears")
    ok_cli_as(db, MANAGER, "credit-account", "release", "--owner-id", "1")
    ok_cli_as(db, MANAGER, "payment-plan", "cancel", "1", "--reason", "renegotiating")
    code, err = err_cli_as(db, ACTOR, capsys, "credit-account", "show", "--owner-id", "99")
    assert code == 1 and "no credit account" in err
    code, err = err_cli_as(
        db, MANAGER, capsys, "credit-account", "set", "--owner-id", "1", "--credit-limit", "lots"
    )
    assert code == 2 and "validation_error" in err
    code, _err = err_cli_as(
        db,
        ACTOR,
        capsys,
        "debt-chase",
        "record",
        "--owner-id",
        "1",
        "--channel",
        "email",
        "--stage",
        "referral",
        "--outcome",
        "x",
    )
    assert code == 1
    code, _err = err_cli_as(db, MANAGER, capsys, "credit-account", "close", "--owner-id", "1")
    assert code == 1  # debt remains


def test_credit_strict_actor_permissions(tmp_path: Path) -> None:
    db = tmp_path / "clinic.db"
    ok_cli_as(db, "root", "init")
    for name, role in (
        ("root", "admin"),
        ("mgr", "manager"),
        ("cash", "cashier"),
        ("rec", "receptionist"),
    ):
        ok_cli_as(db, "root", "actor", "add", "--name", name, "--role", role)
    ok_cli_as(db, "root", "settings", "strict-actor", "--on")
    ok_cli_as(db, "rec", "owner", "add", "--name", "Ada", "--email", "ada@example.com")
    ok_cli_as(db, "rec", "invoice", "create", "--owner-id", "1")
    ok_cli_as(
        db, "rec", "invoice", "add-line", "1", "--description", "Consult", "--unit-price", "60.00"
    )
    ok_cli_as(db, "mgr", "invoice", "issue", "1")
    assert (
        run_cli_as(
            db, "rec", "credit-account", "set", "--owner-id", "1", "--credit-limit", "100.00"
        )
        == 1
    )
    ok_cli_as(db, "mgr", "credit-account", "set", "--owner-id", "1", "--credit-limit", "100.00")
    ok_cli_as(
        db,
        "rec",
        "debt-chase",
        "record",
        "--owner-id",
        "1",
        "--channel",
        "email",
        "--stage",
        "reminder",
        "--outcome",
        "sent",
    )
    assert (
        run_cli_as(
            db,
            "rec",
            "payment-plan",
            "create",
            "--owner-id",
            "1",
            "--instalments",
            "2",
            "--frequency",
            "weekly",
        )
        == 1
    )
    ok_cli_as(
        db,
        "cash",
        "payment-plan",
        "create",
        "--owner-id",
        "1",
        "--instalments",
        "2",
        "--frequency",
        "weekly",
        "--started-on",
        "2026-01-05",
    )
    assert (
        run_cli_as(db, "rec", "payment-plan", "pay", "1", "--sequence", "1", "--amount", "30.00")
        == 1
    )
    ok_cli_as(
        db,
        "cash",
        "payment-plan",
        "pay",
        "1",
        "--sequence",
        "1",
        "--amount",
        "30.00",
        "--paid-on",
        "2026-01-05",
    )
    assert run_cli_as(db, "cash", "credit-account", "hold", "--owner-id", "1", "--reason", "x") == 1
    ok_cli_as(db, "rec", "debt", "aged", "--owner-id", "1")  # reads stay open


def test_export_health_and_migration_46(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    owner_id = clinic["owner_id"]
    account(store, owner_id)
    debt_invoice(store, owner_id, "30.00")
    chase(store, owner_id, "reminder")
    plan(store, owner_id, instalments=1)
    assert store.schema_version == 46
    health = health_report(store)
    assert health["status"] == "ok"
    counts = health["counts"]
    assert isinstance(counts, dict)
    assert counts["credit_accounts"] == counts["debt_chases"] == 1
    assert counts["payment_plans"] == counts["payment_plan_instalments"] == 1
    assert_export_only(
        store,
        tmp_path,
        ("credit_accounts", "debt_chases", "payment_plans", "payment_plan_instalments"),
    )
    legacy = tmp_path / "legacy.db"
    seed_legacy_owner(database_at_schema(legacy, 45))
    with Store(legacy) as upgraded:
        assert upgraded.schema_version == 46
        assert {
            "credit_accounts",
            "debt_chases",
            "payment_plans",
            "payment_plan_instalments",
        } <= table_names(upgraded)
        with pytest.raises(NotFoundError, match="no credit account"):
            get_credit_account(upgraded, 1)
