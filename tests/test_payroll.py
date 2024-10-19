"""Payroll hours: timesheets from rotas, rates, approval and export.

Seeded through domain creators; the upgrade test starts from schema
25, and one generation test rewrites a shift row raw because a
published shift cannot move through the domain - that is exactly the
drift regeneration must reconcile.
"""

from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import Any

import pytest
from tests.conftest import (
    ACTOR,
    assert_export_only,
    database_at_schema,
    err_cli_as,
    ok_json_as,
    raw_sql,
    run_cli_as,
    table_names,
)

from vetora.branches import create_branch, deactivate_branch
from vetora.errors import (
    ConflictError,
    InvalidStateError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from vetora.health import health_report
from vetora.payroll import (
    create_timesheet,
    effective_rate_cents,
    fetch_period,
    get_timesheet,
    list_pay_rates,
    list_timesheets,
    set_pay_rate,
)
from vetora.payroll_entries import (
    add_timesheet_entry,
    generate_timesheet_entries,
    remove_timesheet_entry,
)
from vetora.payroll_lifecycle import approve_timesheet, lock_timesheet, submit_timesheet
from vetora.payroll_report import export_timesheet, timesheet_report
from vetora.permissions import authorize, create_actor, set_strict_actor
from vetora.registry import create_staff
from vetora.rota import publish_week
from vetora.rota_shifts import cancel_shift, complete_shift, create_shift
from vetora.store import Store


def period(
    store: Store,
    *,
    starts_on: str = "2026-01-05",
    ends_on: str = "2026-01-11",
    branch: str | None = None,
    actor: str = "alice",
) -> dict[str, Any]:
    return create_timesheet(store, actor=actor, starts_on=starts_on, ends_on=ends_on, branch=branch)


def rate(
    store: Store, staff_id: int, hourly: str = "20.00", effective_from: str = "2026-01-01"
) -> dict[str, Any]:
    return set_pay_rate(
        store, actor="manager", staff_id=staff_id, hourly=hourly, effective_from=effective_from
    )


def manual(
    store: Store,
    period_id: int,
    staff_id: int,
    work_date: str,
    minutes: int,
    kind: str = "regular",
) -> dict[str, Any]:
    return add_timesheet_entry(
        store,
        actor="alice",
        period_id=period_id,
        staff_id=staff_id,
        work_date=work_date,
        minutes=minutes,
        kind=kind,
    )


def shift(store: Store, staff_id: int, starts_at: str, ends_at: str) -> dict[str, Any]:
    return create_shift(store, actor=ACTOR, staff_id=staff_id, starts_at=starts_at, ends_at=ends_at)


def approved_period(store: Store, clinic: dict[str, int]) -> int:
    """One manual day for the vet, rate set, submitted and approved."""
    sheet = period(store)
    rate(store, clinic["veterinarian_id"])
    manual(store, int(sheet["id"]), clinic["veterinarian_id"], "2026-01-05", 480)
    submit_timesheet(store, actor="bob", period_id=int(sheet["id"]))
    approve_timesheet(store, actor="carol", period_id=int(sheet["id"]))
    return int(sheet["id"])


def test_period_windows_never_overlap_per_branch(store: Store) -> None:
    create_branch(store, actor=ACTOR, code="NORTH", name="North site")
    first = period(store)
    assert first["status"] == "open" and first["branch_code"] == "MAIN"
    assert first["entry_count"] == 0 and first["total_minutes"] == 0
    with pytest.raises(ConflictError, match="already has timesheet period 1"):
        period(store, starts_on="2026-01-11", ends_on="2026-01-17")
    with pytest.raises(ConflictError, match="overlapping"):
        period(store, starts_on="2025-12-29", ends_on="2026-01-05")
    # Adjacent is fine, and the same window at another branch is fine.
    assert period(store, starts_on="2026-01-12", ends_on="2026-01-18")["id"] == 2
    assert period(store, branch="NORTH")["branch_code"] == "NORTH"
    assert [row["id"] for row in list_timesheets(store, branch="MAIN")] == [2, 1]
    assert [row["id"] for row in list_timesheets(store, status="open", limit=2)] == [2, 3]
    shown = get_timesheet(store, 1)
    assert shown["entries"] == [] and shown["created_by"] == "alice"
    with pytest.raises(ValidationError, match="must not be before"):
        period(store, starts_on="2026-02-02", ends_on="2026-02-01")
    with pytest.raises(ValidationError, match="at most 366 days"):
        period(store, starts_on="2027-01-01", ends_on="2028-01-02")
    with pytest.raises(ValidationError, match="not an ISO date"):
        period(store, starts_on="05/01/2026")
    with pytest.raises(ValidationError, match="actor must not be blank"):
        period(store, actor="  ")
    with pytest.raises(NotFoundError, match="timesheet period 999"):
        fetch_period(store, 999)
    with pytest.raises(ValidationError, match="status must be one of"):
        list_timesheets(store, status="paid")
    with pytest.raises(ValidationError, match="limit must be positive"):
        list_timesheets(store, limit=0)


def test_pay_rates_are_effective_dated_and_correctable(
    store: Store, clinic: dict[str, int]
) -> None:
    vet = clinic["veterinarian_id"]
    assert effective_rate_cents(store, vet, "2026-01-05") is None
    made = rate(store, vet, "20.00", "2026-01-01")
    assert made["hourly_cents"] == 2000 and made["hourly"] == "20.00"
    rate(store, vet, "22.50", "2026-01-07")
    assert effective_rate_cents(store, vet, "2025-12-31") is None
    assert effective_rate_cents(store, vet, "2026-01-06") == 2000
    assert effective_rate_cents(store, vet, "2026-01-07") == 2250
    assert effective_rate_cents(store, vet, "2026-03-01") == 2250
    # Same staff, same date: a correction replaces, never duplicates.
    fixed = rate(store, vet, "21.00", "2026-01-01")
    assert fixed["id"] == made["id"] and fixed["hourly_cents"] == 2100
    rows = list_pay_rates(store, staff_id=vet)
    assert [(row["effective_from"], row["hourly"]) for row in rows] == [
        ("2026-01-01", "21.00"),
        ("2026-01-07", "22.50"),
    ]
    assert len(list_pay_rates(store)) == 2
    for hourly in ("0.00", "-5.00", "10000.01"):
        with pytest.raises(ValidationError, match="hourly rate cents"):
            rate(store, vet, hourly, "2026-02-01")
    with pytest.raises(ValidationError, match="at most two places"):
        rate(store, vet, "20.005", "2026-02-01")
    with pytest.raises(NotFoundError, match="staff"):
        rate(store, 999)
    with pytest.raises(NotFoundError, match="staff"):
        list_pay_rates(store, staff_id=999)
    with pytest.raises(ValidationError, match="limit must be positive"):
        list_pay_rates(store, limit=0)


def test_generation_pays_only_published_and_completed_shifts(
    store: Store, clinic: dict[str, int]
) -> None:
    vet, nurse = clinic["veterinarian_id"], clinic["nurse_id"]
    planned = shift(store, vet, "2026-02-03T08:00:00Z", "2026-02-03T16:00:00Z")
    sheet = period(store, starts_on="2026-02-02", ends_on="2026-02-08")
    result = generate_timesheet_entries(store, actor="alice", period_id=int(sheet["id"]))
    assert result["created"] == 0 and result["entry_count"] == 0  # draft pays nobody
    publish_week(store, actor="manager", branch=None, week_start="2026-02-02")
    cover = shift(store, nurse, "2026-02-04T08:00:00Z", "2026-02-04T12:00:00Z")
    cancelled = shift(store, nurse, "2026-02-05T08:00:00Z", "2026-02-05T16:00:00Z")
    cancel_shift(store, actor=ACTOR, shift_id=int(cancelled["id"]), reason="sick")
    complete_shift(store, actor=ACTOR, shift_id=int(planned["id"]))
    result = generate_timesheet_entries(store, actor="alice", period_id=int(sheet["id"]))
    assert (result["created"], result["total_minutes"]) == (2, 720)
    entries = get_timesheet(store, int(sheet["id"]))["entries"]
    assert [
        (row["staff_id"], row["work_date"], row["minutes"], row["source"]) for row in entries
    ] == [
        (vet, "2026-02-03", 480, "rota"),
        (nurse, "2026-02-04", 240, "rota"),
    ]
    assert entries[0]["shift_id"] == planned["id"] and entries[1]["shift_id"] == cover["id"]
    # Idempotent: a second run changes and duplicates nothing.
    again = generate_timesheet_entries(store, actor="alice", period_id=int(sheet["id"]))
    assert (again["created"], again["updated"], again["removed"], again["unchanged"]) == (
        0,
        0,
        0,
        2,
    )
    # Cancelling a paid shift removes its entry on regeneration.
    cancel_shift(store, actor=ACTOR, shift_id=int(cover["id"]), reason="clinic closed")
    pruned = generate_timesheet_entries(store, actor="alice", period_id=int(sheet["id"]))
    assert pruned["removed"] == 1 and pruned["entry_count"] == 1


def test_generation_clips_to_period_and_reconciles_drift(
    store: Store, clinic: dict[str, int]
) -> None:
    vet, nurse = clinic["veterinarian_id"], clinic["nurse_id"]
    night = shift(store, vet, "2026-01-04T20:00:00Z", "2026-01-05T04:00:00Z")
    publish_week(store, actor="manager", branch=None, week_start="2025-12-29")
    late = shift(store, nurse, "2026-01-11T20:00:00Z", "2026-01-12T04:00:00Z")
    publish_week(store, actor="manager", branch=None, week_start="2026-01-05")
    sheet = period(store)
    manual(store, int(sheet["id"]), nurse, "2026-01-06", 120, kind="on_call")
    result = generate_timesheet_entries(store, actor="alice", period_id=int(sheet["id"]))
    assert result["created"] == 2
    entries = get_timesheet(store, int(sheet["id"]))["entries"]
    clipped = {
        (row["shift_id"], row["work_date"]): row["minutes"] for row in entries if row["shift_id"]
    }
    # Only the part inside the period pays, on the day that part starts.
    assert clipped == {(night["id"], "2026-01-05"): 240, (late["id"], "2026-01-11"): 240}
    # Drift the domain cannot produce (a published shift cannot move):
    # regeneration updates minutes and staff, and keeps the manual row.
    raw_sql(
        store, "UPDATE shifts SET ends_at = '2026-01-05T05:00:00Z' WHERE id = ?", (night["id"],)
    )
    raw_sql(store, "UPDATE shifts SET staff_id = ? WHERE id = ?", (vet, late["id"]))
    reconciled = generate_timesheet_entries(store, actor="alice", period_id=int(sheet["id"]))
    assert (reconciled["updated"], reconciled["unchanged"], reconciled["entry_count"]) == (2, 0, 3)
    rows = get_timesheet(store, int(sheet["id"]))["entries"]
    assert [row["minutes"] for row in rows if row["source"] == "manual"] == [120]
    assert sorted(row["staff_id"] for row in rows if row["source"] == "rota") == [vet, vet]
    assert sorted(row["minutes"] for row in rows if row["source"] == "rota") == [240, 300]


def test_manual_entries_respect_the_day_and_the_period(
    store: Store, clinic: dict[str, int]
) -> None:
    vet = clinic["veterinarian_id"]
    sheet = period(store)
    entry = manual(store, int(sheet["id"]), vet, "2026-01-05", 1000)
    assert entry["source"] == "manual" and entry["shift_id"] is None
    topped = manual(store, int(sheet["id"]), vet, "2026-01-05", 440, kind="overtime")
    assert topped["kind"] == "overtime"  # exactly 1440 in the day is allowed
    with pytest.raises(ConflictError, match="already has 1440 minutes"):
        manual(store, int(sheet["id"]), vet, "2026-01-05", 1)
    for minutes in (0, 1441):
        with pytest.raises(ValidationError, match="minutes must be between"):
            manual(store, int(sheet["id"]), vet, "2026-01-06", minutes)
    with pytest.raises(ValidationError, match="outside period"):
        manual(store, int(sheet["id"]), vet, "2026-01-12", 60)
    with pytest.raises(ValidationError, match="kind must be one of"):
        manual(store, int(sheet["id"]), vet, "2026-01-06", 60, kind="holiday")
    with pytest.raises(NotFoundError, match="staff"):
        manual(store, int(sheet["id"]), 999, "2026-01-06", 60)
    with pytest.raises(ValidationError, match="note must be at most"):
        add_timesheet_entry(
            store,
            actor="alice",
            period_id=int(sheet["id"]),
            staff_id=vet,
            work_date="2026-01-06",
            minutes=60,
            note="x" * 301,
        )
    other = period(store, starts_on="2026-01-12", ends_on="2026-01-18")
    with pytest.raises(NotFoundError, match="has no entry"):
        remove_timesheet_entry(
            store, actor="alice", period_id=int(other["id"]), entry_id=int(entry["id"])
        )
    removed = remove_timesheet_entry(
        store, actor="alice", period_id=int(sheet["id"]), entry_id=int(entry["id"])
    )
    assert removed == {"period_id": sheet["id"], "entry_id": entry["id"], "removed": True}
    with pytest.raises(NotFoundError, match="entry 999"):
        remove_timesheet_entry(store, actor="alice", period_id=int(sheet["id"]), entry_id=999)


def test_generation_refuses_a_day_over_the_cap(store: Store, clinic: dict[str, int]) -> None:
    vet = clinic["veterinarian_id"]
    shift(store, vet, "2026-01-05T08:00:00Z", "2026-01-05T18:00:00Z")
    publish_week(store, actor="manager", branch=None, week_start="2026-01-05")
    sheet = period(store)
    manual(store, int(sheet["id"]), vet, "2026-01-05", 1000, kind="leave")
    with pytest.raises(ConflictError, match="would have 1600 minutes"):
        generate_timesheet_entries(store, actor="alice", period_id=int(sheet["id"]))
    # The refusal writes nothing: only the manual row exists.
    entries = get_timesheet(store, int(sheet["id"]))["entries"]
    assert [(row["source"], row["minutes"]) for row in entries] == [("manual", 1000)]


def test_overtime_flags_and_exact_gross(store: Store, clinic: dict[str, int]) -> None:
    vet, nurse = clinic["veterinarian_id"], clinic["nurse_id"]
    sheet = period(store)
    rate(store, vet, "20.00")
    rate(store, nurse, "10.00")
    for day in range(5, 10):  # five 10-hour days: daily and weekly OT agree
        manual(store, int(sheet["id"]), vet, f"2026-01-{day:02d}", 600)
    for day in range(5, 11):  # six 8-hour days: weekly OT only
        manual(store, int(sheet["id"]), nurse, f"2026-01-{day:02d}", 480)
    manual(store, int(sheet["id"]), nurse, "2026-01-11", 480, kind="leave")
    report = timesheet_report(store, int(sheet["id"]))
    by_staff = {row["staff_id"]: row for row in report["staff"]}
    assert by_staff[vet]["daily_overtime_minutes"] == 600
    assert by_staff[vet]["weekly_overtime_minutes"] == 600
    assert by_staff[vet]["overtime_minutes"] == 600  # never double-counted
    assert by_staff[vet]["gross_cents"] == 100_000 and by_staff[vet]["gross"] == "1000.00"
    # Leave is paid but manufactures no overtime.
    assert by_staff[nurse]["daily_overtime_minutes"] == 0
    assert by_staff[nurse]["weekly_overtime_minutes"] == 480
    assert by_staff[nurse]["total_minutes"] == 3360
    assert by_staff[nurse]["worked_minutes"] == 2880
    assert by_staff[nurse]["gross_cents"] == 56_000
    assert report["complete"] is True and report["missing_rates"] == []
    assert report["total_gross_cents"] == 156_000
    assert report["rounding"] == "half_up_per_staff_total"


def test_gross_rounds_half_up_once_per_person(store: Store, clinic: dict[str, int]) -> None:
    vet, nurse = clinic["veterinarian_id"], clinic["nurse_id"]
    sheet = period(store)
    rate(store, vet, "10.01")
    rate(store, nurse, "10.01")
    for day in (5, 6, 7):  # 3 x 1 minute: per-entry would pay 51, per-person 50
        manual(store, int(sheet["id"]), vet, f"2026-01-{day:02d}", 1)
    manual(store, int(sheet["id"]), nurse, "2026-01-05", 30)  # exactly half a cent up
    report = timesheet_report(store, int(sheet["id"]))
    gross = {row["staff_id"]: row["gross_cents"] for row in report["staff"]}
    assert gross == {vet: 50, nurse: 501}


def test_rate_change_mid_period_and_missing_rate_refusal(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    vet = clinic["veterinarian_id"]
    sheet = period(store)
    rate(store, vet, "10.00", "2026-01-06")
    rate(store, vet, "20.00", "2026-01-07")
    manual(store, int(sheet["id"]), vet, "2026-01-05", 60)  # before any rate
    manual(store, int(sheet["id"]), vet, "2026-01-06", 60)
    manual(store, int(sheet["id"]), vet, "2026-01-07", 60)
    report = timesheet_report(store, int(sheet["id"]))
    assert report["complete"] is False and report["total_gross_cents"] is None
    assert report["staff"][0]["gross_cents"] is None
    assert report["missing_rates"] == [
        {"staff_id": vet, "staff_name": "Grace Hopper", "work_dates": ["2026-01-05"]}
    ]
    submit_timesheet(store, actor="bob", period_id=int(sheet["id"]))
    approve_timesheet(store, actor="carol", period_id=int(sheet["id"]))
    with pytest.raises(InvalidStateError, match="no pay rate in force for staff 1"):
        export_timesheet(
            store, actor="manager", period_id=int(sheet["id"]), out_path=str(tmp_path / "p.csv")
        )
    assert fetch_period(store, int(sheet["id"]))["status"] == "approved"
    # A backdated rate fixes it; each day pays at its own rate.
    rate(store, vet, "5.00", "2026-01-01")
    exported = export_timesheet(
        store, actor="manager", period_id=int(sheet["id"]), out_path=str(tmp_path / "p.csv")
    )
    assert exported["total_gross_cents"] == 500 + 1000 + 2000


def test_lifecycle_segregation_and_lock_after_export(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    sheet = period(store)
    with pytest.raises(InvalidStateError, match="has no entries"):
        submit_timesheet(store, actor="bob", period_id=int(sheet["id"]))
    with pytest.raises(InvalidStateError, match="cannot become approved"):
        approve_timesheet(store, actor="carol", period_id=int(sheet["id"]))
    manual(store, int(sheet["id"]), clinic["veterinarian_id"], "2026-01-05", 480)
    rate(store, clinic["veterinarian_id"])
    submitted = submit_timesheet(store, actor="bob", period_id=int(sheet["id"]))
    assert submitted["submitted_by"] == "bob" and submitted["submitted_at"]
    for actor in ("alice", "bob"):  # creator and submitter are both barred
        with pytest.raises(InvalidStateError, match="approver must differ"):
            approve_timesheet(store, actor=actor, period_id=int(sheet["id"]))
    with pytest.raises(InvalidStateError, match="only.*while it is open"):
        manual(store, int(sheet["id"]), clinic["nurse_id"], "2026-01-06", 60)
    with pytest.raises(InvalidStateError, match="cannot become exported"):
        export_timesheet(
            store, actor="manager", period_id=int(sheet["id"]), out_path=str(tmp_path / "p.csv")
        )
    with pytest.raises(InvalidStateError, match="cannot become locked"):
        lock_timesheet(store, actor="manager", period_id=int(sheet["id"]))
    approved = approve_timesheet(store, actor="carol", period_id=int(sheet["id"]))
    assert approved["approved_by"] == "carol" and approved["approved_at"]
    with pytest.raises(InvalidStateError, match="cannot become locked"):
        lock_timesheet(store, actor="manager", period_id=int(sheet["id"]))
    exported = export_timesheet(
        store, actor="manager", period_id=int(sheet["id"]), out_path=str(tmp_path / "p.csv")
    )
    assert exported["status"] == "exported" and exported["rows"] == 1
    assert fetch_period(store, int(sheet["id"]))["exported_at"]
    with pytest.raises(InvalidStateError, match="cannot become exported"):
        export_timesheet(
            store, actor="manager", period_id=int(sheet["id"]), out_path=str(tmp_path / "q.csv")
        )
    locked = lock_timesheet(store, actor="manager", period_id=int(sheet["id"]))
    assert locked["status"] == "locked"
    with pytest.raises(InvalidStateError, match="it is final"):
        lock_timesheet(store, actor="manager", period_id=int(sheet["id"]))


def test_export_csv_is_neutralised_and_private(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    formula = create_staff(
        store, actor=ACTOR, full_name="=cmd|calc", role="nurse", email="cmd@example.com"
    )
    sheet = period(store)
    rate(store, int(formula["id"]), "12.00")
    manual(store, int(sheet["id"]), int(formula["id"]), "2026-01-05", 90)
    submit_timesheet(store, actor="bob", period_id=int(sheet["id"]))
    approve_timesheet(store, actor="carol", period_id=int(sheet["id"]))
    out = tmp_path / "nested" / "payroll.csv"
    result = export_timesheet(store, actor="manager", period_id=int(sheet["id"]), out_path=str(out))
    assert result["total_gross"] == "18.00" and result["staff"][0]["staff_name"] == "=cmd|calc"
    text = out.read_text(encoding="utf-8")
    assert "'=cmd|calc" in text and ",90,90,0,1800,18.00" in text
    assert stat.S_IMODE(out.stat().st_mode) == 0o600


def test_open_period_blocks_branch_deactivation(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    create_branch(store, actor=ACTOR, code="NORTH", name="North site")
    sheet = period(store, branch="NORTH")
    with pytest.raises(InvalidStateError, match="1 open timesheet period"):
        deactivate_branch(store, actor=ACTOR, ref="NORTH")
    rate(store, clinic["nurse_id"])
    manual(store, int(sheet["id"]), clinic["nurse_id"], "2026-01-05", 240)
    submit_timesheet(store, actor="bob", period_id=int(sheet["id"]))
    approve_timesheet(store, actor="carol", period_id=int(sheet["id"]))
    export_timesheet(
        store, actor="manager", period_id=int(sheet["id"]), out_path=str(tmp_path / "n.csv")
    )
    with pytest.raises(InvalidStateError, match="open timesheet"):
        deactivate_branch(store, actor=ACTOR, ref="NORTH")
    lock_timesheet(store, actor="manager", period_id=int(sheet["id"]))
    assert deactivate_branch(store, actor=ACTOR, ref="NORTH")["status"] == "inactive"


def test_health_transfer_and_upgrade(store: Store, clinic: dict[str, int], tmp_path: Path) -> None:
    sheet_id = approved_period(store, clinic)
    assert sheet_id == 1
    counts = health_report(store)["counts"]
    assert counts["pay_rates"] == 1
    assert counts["timesheet_periods"] == 1 and counts["timesheet_entries"] == 1
    assert_export_only(store, tmp_path, ("pay_rates", "timesheet_periods", "timesheet_entries"))
    path = tmp_path / "old.db"
    database_at_schema(path, 25).close()
    with Store(path) as upgraded:
        assert upgraded.schema_version == 26
        tables = {"pay_rates", "timesheet_periods", "timesheet_entries"}
        assert tables <= table_names(upgraded)
        assert health_report(upgraded)["counts"]["timesheet_periods"] == 0


def test_strict_mode_payroll_permissions(store: Store) -> None:
    create_actor(store, actor=ACTOR, name="root", role="admin")
    create_actor(store, actor=ACTOR, name="mgr", role="manager")
    create_actor(store, actor=ACTOR, name="desk", role="receptionist")
    set_strict_actor(store, actor="root", enabled=True)
    for command, action in (
        ("pay-rate", "set"),
        ("pay-rate", "list"),
        ("timesheet", "approve"),
        ("timesheet", "export"),
        ("timesheet", "lock"),
    ):
        with pytest.raises(PermissionDeniedError, match="needs manager"):
            authorize(store, actor="desk", command=command, action=action)
        authorize(store, actor="mgr", command=command, action=action)
    for action in ("create", "generate", "entry-add", "entry-remove", "submit"):
        authorize(store, actor="desk", command="timesheet", action=action)
    authorize(store, actor="ghost", command="timesheet", action="report")  # a read


def test_payroll_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    assert run_cli_as(db, ACTOR, "init") == 0
    capsys.readouterr()
    ok_json_as(
        db,
        "manager",
        capsys,
        "staff",
        "add",
        "--name",
        "Grace",
        "--role",
        "veterinarian",
        "--email",
        "grace@example.com",
    )
    made_rate = ok_json_as(
        db,
        "manager",
        capsys,
        "pay-rate",
        "set",
        "--staff-id",
        "1",
        "--hourly",
        "60.00",
        "--effective-from",
        "2026-01-01",
    )
    assert isinstance(made_rate, dict) and made_rate["hourly"] == "60.00"
    ok_json_as(
        db,
        "manager",
        capsys,
        "rota",
        "add",
        "--staff-id",
        "1",
        "--starts-at",
        "2026-01-05T08:00:00Z",
        "--ends-at",
        "2026-01-05T18:00:00Z",
    )
    ok_json_as(db, "manager", capsys, "rota", "publish", "--week", "2026-01-05")
    sheet = ok_json_as(
        db,
        "alice",
        capsys,
        "timesheet",
        "create",
        "--starts-on",
        "2026-01-05",
        "--ends-on",
        "2026-01-11",
    )
    assert isinstance(sheet, dict) and sheet["id"] == 1 and sheet["status"] == "open"
    overlap, err = err_cli_as(
        db,
        "alice",
        capsys,
        "timesheet",
        "create",
        "--starts-on",
        "2026-01-06",
        "--ends-on",
        "2026-01-12",
    )
    assert overlap == 1 and "already has timesheet period" in err
    generated = ok_json_as(db, "alice", capsys, "timesheet", "generate", "1")
    assert isinstance(generated, dict) and generated["created"] == 1
    added = ok_json_as(
        db,
        "alice",
        capsys,
        "timesheet",
        "entry-add",
        "1",
        "--staff-id",
        "1",
        "--work-date",
        "2026-01-06",
        "--minutes",
        "120",
        "--kind",
        "on_call",
        "--note",
        "phone cover",
    )
    assert isinstance(added, dict) and added["kind"] == "on_call"
    shown = ok_json_as(db, ACTOR, capsys, "timesheet", "show", "1")
    assert isinstance(shown, dict) and len(shown["entries"]) == 2
    report = ok_json_as(db, ACTOR, capsys, "timesheet", "report", "1")
    assert isinstance(report, dict) and report["total_gross_cents"] == 72_000
    assert report["staff"][0]["overtime_minutes"] == 120
    removed = ok_json_as(db, "alice", capsys, "timesheet", "entry-remove", "1", "2")
    assert isinstance(removed, dict) and removed["removed"] is True
    ok_json_as(db, "bob", capsys, "timesheet", "submit", "1")
    barred, err = err_cli_as(db, "alice", capsys, "timesheet", "approve", "1")
    assert barred == 1 and "approver must differ" in err
    ok_json_as(db, "carol", capsys, "timesheet", "approve", "1")
    out = tmp_path / "payroll.csv"
    exported = ok_json_as(db, "manager", capsys, "timesheet", "export", "1", "--out", str(out))
    assert isinstance(exported, dict) and exported["total_gross"] == "600.00"
    assert "1,MAIN,2026-01-05,2026-01-11,1,Grace,600,600,120,60000,600.00" in out.read_text(
        encoding="utf-8"
    )
    locked = ok_json_as(db, "manager", capsys, "timesheet", "lock", "1")
    assert isinstance(locked, dict) and locked["status"] == "locked"
    listed = ok_json_as(db, ACTOR, capsys, "timesheet", "list", "--status", "locked")
    assert isinstance(listed, list) and len(listed) == 1
    rates = ok_json_as(db, "manager", capsys, "pay-rate", "list", "--staff-id", "1")
    assert isinstance(rates, list) and rates[0]["hourly_cents"] == 6000
    assert err_cli_as(db, ACTOR, capsys, "timesheet", "show", "999")[0] == 1
    bad = err_cli_as(
        db,
        "alice",
        capsys,
        "timesheet",
        "create",
        "--starts-on",
        "2026-02-30",
        "--ends-on",
        "2026-03-01",
    )
    assert bad[0] == 2
    # The audit trail names every payroll step.
    audit = ok_json_as(db, ACTOR, capsys, "audit", "list", "--entity", "timesheet_period")
    assert isinstance(audit, list)
    actions = [row["action"] for row in audit]
    assert actions.count("status") == 3 and "generate" in actions and "export" in actions
    assert json.dumps(actions)  # actions are plain JSON strings
