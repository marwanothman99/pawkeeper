"""Staff professional registration and CPD records, targets, reports."""

from __future__ import annotations

import shlex
import sys
from pathlib import Path
from typing import Any

import pytest

from pawkeeper.branches import create_branch
from pawkeeper.clinical import open_visit
from pawkeeper.cpd import (
    cpd_category_summary,
    cpd_shortfall,
    cpd_summary,
    get_cpd_record,
    list_cpd_records,
    list_cpd_requirements,
    record_cpd,
    set_cpd_requirement,
)
from pawkeeper.errors import (
    ConflictError,
    InvalidStateError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from pawkeeper.health import health_report
from pawkeeper.permissions import authorize, create_actor, set_strict_actor
from pawkeeper.registry import create_staff
from pawkeeper.results_cpd import (
    CpdCategorySummary,
    CpdRecord,
    CpdRequirement,
    CpdStaffSummary,
    OverdueRegistration,
    RegistrationBranchSummary,
    StaffRegistration,
)
from pawkeeper.staff_registration import (
    change_registration_status,
    create_registration,
    get_registration,
    list_registrations,
    renew_registration,
)
from pawkeeper.staff_registration_reporting import (
    registration_branch_summary,
    registration_expiring,
    registration_renewal_overdue,
)
from pawkeeper.store import Store
from tests.conftest import (
    ACTOR,
    actor_values,
    assert_export_only,
    create_inactive_veterinarian,
    database_at_schema,
    err_cli_as,
    merged,
    ok_json_as,
    quality_findings,
    raw_sql,
    seed_legacy_owner,
    seeded_cli_db,
    table_names,
)


def registration(store: Store, staff_id: int, **overrides: Any) -> dict[str, Any]:
    values = actor_values(
        staff_id=staff_id,
        body="Veterinary Council",
        registration_number="VC-1001",
        registered_on="2024-01-01",
        renews_on="2027-01-01",
    )
    return dict(create_registration(store, **merged(values, overrides)))


def cpd(store: Store, staff_id: int, **overrides: Any) -> dict[str, Any]:
    values = actor_values(
        staff_id=staff_id,
        title="Anaesthesia update",
        provider="CPD College",
        completed_on="2026-03-01",
        hours="7.5",
        category="clinical",
        evidence_reference="CERT-9",
    )
    return dict(record_cpd(store, **merged(values, overrides)))


def test_registration_create_list_and_key_pin(store: Store, clinic: dict[str, int]) -> None:
    row = registration(store, clinic["veterinarian_id"])
    assert set(row) == set(StaffRegistration.__annotations__)
    assert row["staff_name"] == "Grace Hopper" and row["branch_code"] == "MAIN"
    assert row["status"] == "active" and row["status_reason"] is None
    nurse = registration(
        store,
        clinic["nurse_id"],
        body="Nursing Board",
        registration_number="NB-7",
        renews_on="2026-06-01",
    )
    assert [item["id"] for item in list_registrations(store)] == [nurse["id"], row["id"]]
    assert [item["id"] for item in list_registrations(store, status="active", branch="MAIN")] == [
        nurse["id"],
        row["id"],
    ]
    assert list_registrations(store, body="Other Body") == []
    assert get_registration(store, row["id"])["registration_number"] == "VC-1001"
    with pytest.raises(NotFoundError, match="staff registration 9999"):
        get_registration(store, 9999)
    audit = store.connection.execute(
        "SELECT actor, action, entity FROM audit_log WHERE entity = 'staff_registration'"
    ).fetchall()
    assert [(row[0], row[1]) for row in audit] == [(ACTOR, "create"), (ACTOR, "create")]


def test_registration_duplicates_refused(store: Store, clinic: dict[str, int]) -> None:
    registration(store, clinic["veterinarian_id"])
    # Same body and number is the same credential, whoever it names.
    with pytest.raises(ConflictError, match="already exists for staff member"):
        registration(store, clinic["nurse_id"])
    # One active registration per staff member and body.
    with pytest.raises(ConflictError, match="already has an active registration"):
        registration(store, clinic["veterinarian_id"], registration_number="VC-2002")
    # A lapsed second row is history, and the same number at another
    # body is a different credential.
    lapsed = registration(
        store,
        clinic["veterinarian_id"],
        registration_number="VC-0999",
        registered_on="2020-01-01",
        renews_on="2023-01-01",
        status="lapsed",
    )
    assert lapsed["status"] == "lapsed"
    other = registration(store, clinic["nurse_id"], body="Other Council")
    assert other["registration_number"] == "VC-1001"


@pytest.mark.parametrize(
    "overrides",
    [
        {"body": "  "},
        {"registration_number": ""},
        {"registered_on": "2999-01-01"},
        {"renews_on": "2024-01-01"},
        {"renews_on": "2023-12-31"},
        {"status": "pending"},
        {"status": "suspended"},
        {"status": "active", "status_reason": "why"},
        {"staff_id": 9999},
        {"staff_id": 0},
    ],
)
def test_registration_validation(
    store: Store, clinic: dict[str, int], overrides: dict[str, Any]
) -> None:
    values = {"staff_id": clinic["veterinarian_id"], **overrides}
    with pytest.raises((ValidationError, NotFoundError)):
        registration(store, **values)


def test_registration_for_inactive_staff_refused(store: Store) -> None:
    former = create_inactive_veterinarian(store)
    with pytest.raises(InvalidStateError, match="inactive"):
        registration(store, former["id"])
    with pytest.raises(InvalidStateError, match="inactive"):
        cpd(store, former["id"])


def test_registration_status_machine_and_renewal(store: Store, clinic: dict[str, int]) -> None:
    row = registration(store, clinic["veterinarian_id"], renews_on="2026-01-01")
    with pytest.raises(InvalidStateError, match="already|is active and cannot become active"):
        change_registration_status(
            store, actor=ACTOR, registration_id=row["id"], new_status="active"
        )
    with pytest.raises(ValidationError, match="requires a status reason"):
        change_registration_status(
            store, actor=ACTOR, registration_id=row["id"], new_status="suspended"
        )
    suspended = change_registration_status(
        store,
        actor=ACTOR,
        registration_id=row["id"],
        new_status="suspended",
        status_reason="body investigation",
    )
    assert suspended["status_reason"] == "body investigation"
    with pytest.raises(InvalidStateError, match="suspended and cannot be renewed"):
        renew_registration(store, actor=ACTOR, registration_id=row["id"], renews_on="2028-01-01")
    lapsed = change_registration_status(
        store, actor=ACTOR, registration_id=row["id"], new_status="lapsed"
    )
    assert lapsed["status_reason"] is None
    with pytest.raises(ValidationError, match="after the current renewal date"):
        renew_registration(store, actor=ACTOR, registration_id=row["id"], renews_on="2026-01-01")
    renewed = renew_registration(
        store, actor=ACTOR, registration_id=row["id"], renews_on="2028-01-01"
    )
    assert renewed["status"] == "active" and renewed["renews_on"] == "2028-01-01"
    # Renewing early while active just moves the date forward.
    again = renew_registration(
        store, actor=ACTOR, registration_id=row["id"], renews_on="2029-01-01"
    )
    assert again["renews_on"] == "2029-01-01"


def test_registration_overdue_expiring_and_branch_summary(
    store: Store, clinic: dict[str, int]
) -> None:
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    overdue = registration(store, clinic["veterinarian_id"], renews_on="2026-01-01")
    registration(
        store,
        clinic["nurse_id"],
        body="Nursing Board",
        registration_number="NB-7",
        renews_on="2026-07-01",
    )
    rows = registration_renewal_overdue(store, as_of="2026-06-01")
    assert [item["id"] for item in rows] == [overdue["id"]]
    assert rows[0]["days_overdue"] == 151
    assert set(rows[0]) == set(OverdueRegistration.__annotations__)
    expiring = registration_expiring(store, as_of="2026-06-01", within_days=90)
    assert [item["registration_number"] for item in expiring] == ["NB-7"]
    assert expiring[0]["days_until_renewal"] == 30
    assert registration_expiring(store, as_of="2026-06-01", within_days=29) == []
    with pytest.raises(ValidationError, match="within days"):
        registration_expiring(store, within_days=-1)
    summary = registration_branch_summary(store, as_of="2026-06-01")
    assert [item["branch_code"] for item in summary] == ["MAIN", "NORTH"]
    assert set(summary[0]) == set(RegistrationBranchSummary.__annotations__)
    assert summary[0]["active"] == 2 and summary[0]["renewal_overdue"] == 1
    assert summary[1]["active"] == 0 and summary[1]["lapsed"] == 0


def test_cpd_record_list_and_key_pin(store: Store, clinic: dict[str, int]) -> None:
    row = cpd(store, clinic["veterinarian_id"])
    assert set(row) == set(CpdRecord.__annotations__)
    assert row["hours_tenths"] == 75 and row["hours"] == "7.5"
    cpd(
        store,
        clinic["veterinarian_id"],
        title="Practice management",
        completed_on="2025-05-01",
        hours="2",
        category="management",
        evidence_reference=None,
    )
    assert [item["id"] for item in list_cpd_records(store, year=2026)] == [row["id"]]
    assert [item["category"] for item in list_cpd_records(store, category="management")] == [
        "management"
    ]
    assert get_cpd_record(store, row["id"])["evidence_reference"] == "CERT-9"
    with pytest.raises(NotFoundError, match="cpd record 9999"):
        get_cpd_record(store, 9999)


@pytest.mark.parametrize(
    "overrides",
    [
        {"title": " "},
        {"provider": ""},
        {"completed_on": "2999-01-01"},
        {"hours": "0"},
        {"hours": "7.55"},
        {"hours": "100.1"},
        {"hours": "-1"},
        {"hours": "seven"},
        {"category": "admin"},
        {"staff_id": 9999},
    ],
)
def test_cpd_validation(store: Store, clinic: dict[str, int], overrides: dict[str, Any]) -> None:
    values = {"staff_id": clinic["veterinarian_id"], **overrides}
    with pytest.raises((ValidationError, NotFoundError)):
        cpd(store, **values)
    # The boundary itself is allowed: a 100-hour programme.
    row = cpd(store, clinic["veterinarian_id"], hours="100")
    assert row["hours_tenths"] == 1000


def test_cpd_requirement_set_correct_and_list(store: Store) -> None:
    row = set_cpd_requirement(store, actor=ACTOR, role="veterinarian", year=2026, target_hours="35")
    assert set(row) == set(CpdRequirement.__annotations__)
    assert row["target_hours_tenths"] == 350 and row["target_hours"] == "35"
    corrected = set_cpd_requirement(
        store, actor="manager", role="veterinarian", year=2026, target_hours="37.5"
    )
    assert corrected["id"] == row["id"] and corrected["target_hours"] == "37.5"
    assert corrected["updated_by"] == "manager"
    set_cpd_requirement(store, actor=ACTOR, role="nurse", year=2026, target_hours="20")
    assert [item["role"] for item in list_cpd_requirements(store, year=2026)] == [
        "nurse",
        "veterinarian",
    ]
    actions = [
        row[0]
        for row in store.connection.execute(
            "SELECT action FROM audit_log WHERE entity = 'cpd_requirement' ORDER BY id"
        )
    ]
    assert actions == ["create", "update", "create"]
    for overrides in (
        {"role": "manager"},
        {"year": 1999},
        {"year": 2101},
        {"target_hours": "0"},
        {"target_hours": "1000.1"},
        {"target_hours": "35.55"},
    ):
        values = {"actor": ACTOR, "role": "veterinarian", "year": 2027, "target_hours": "35"}
        with pytest.raises(ValidationError):
            set_cpd_requirement(store, **merged(values, overrides))  # type: ignore[arg-type]


def test_cpd_summary_shortfall_and_category(store: Store, clinic: dict[str, int]) -> None:
    set_cpd_requirement(store, actor=ACTOR, role="veterinarian", year=2026, target_hours="35")
    set_cpd_requirement(store, actor=ACTOR, role="nurse", year=2026, target_hours="7.5")
    cpd(store, clinic["veterinarian_id"])
    cpd(store, clinic["nurse_id"], category="welfare", title="Handling course")
    # A receptionist with no target and no records still appears.
    create_staff(
        store,
        actor=ACTOR,
        full_name="Rae Desk",
        role="receptionist",
        email="rae@example.com",
    )
    summary = cpd_summary(store, year=2026)
    assert [item["staff_name"] for item in summary] == ["Alan Turing", "Grace Hopper", "Rae Desk"]
    grace = summary[1]
    assert set(grace) == set(CpdStaffSummary.__annotations__)
    assert grace["hours"] == "7.5" and grace["clinical_tenths"] == 75
    assert grace["shortfall_hours"] == "27.5" and grace["meets_target"] is False
    assert summary[0]["meets_target"] is True and summary[0]["shortfall_tenths"] == 0
    assert summary[2]["target_hours"] is None and summary[2]["meets_target"] is None
    assert summary[2]["records"] == 0 and summary[2]["hours"] == "0"
    shortfall = cpd_shortfall(store, year=2026)
    assert [item["staff_name"] for item in shortfall] == ["Grace Hopper"]
    categories = cpd_category_summary(store, year=2026)
    assert [item["category"] for item in categories] == [
        "clinical",
        "management",
        "welfare",
        "other",
    ]
    assert set(categories[0]) == set(CpdCategorySummary.__annotations__)
    assert categories[0]["hours"] == "7.5" and categories[0]["staff"] == 1
    assert categories[1]["records"] == 0 and categories[1]["hours"] == "0"
    with pytest.raises(ValidationError, match="year"):
        cpd_summary(store, year=1999)


def test_quality_checks_registration_and_cpd(store: Store, clinic: dict[str, int]) -> None:
    registration(store, clinic["veterinarian_id"], renews_on="2026-01-01")
    assert len(quality_findings(store, "staff_registration_lapsed")) == 1
    assert quality_findings(store, "staff_registration_suspended") == []
    # No clinical activity yet, so the activity check stays quiet.
    assert quality_findings(store, "staff_lapsed_clinical_activity") == []
    open_visit(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=clinic["veterinarian_id"],
        started_at="2026-05-20T10:05:00Z",
        presenting_complaint="limp",
    )
    findings = quality_findings(store, "staff_lapsed_clinical_activity")
    assert len(findings) == 1 and findings[0]["entity_id"] == clinic["veterinarian_id"]
    # Renewing into the future clears both registration findings.
    renew_registration(store, actor=ACTOR, registration_id=1, renews_on="2028-01-01")
    assert quality_findings(store, "staff_registration_lapsed") == []
    assert quality_findings(store, "staff_lapsed_clinical_activity") == []
    change_registration_status(
        store,
        actor=ACTOR,
        registration_id=1,
        new_status="suspended",
        status_reason="body investigation",
    )
    assert len(quality_findings(store, "staff_registration_suspended")) == 1
    # Last year's target (2025 against the 2026-06-01 as-of) binds.
    set_cpd_requirement(store, actor=ACTOR, role="veterinarian", year=2025, target_hours="35")
    cpd(store, clinic["veterinarian_id"], completed_on="2025-03-01")
    findings = quality_findings(store, "cpd_shortfall_previous_year")
    assert len(findings) == 1 and "7.5 of 35.0" in str(findings[0]["detail"])
    # Branch filter: MAIN findings survive, NORTH excludes them.
    assert (
        quality_findings(store, "cpd_shortfall_previous_year", as_of="2026-06-01T12:00:00Z")
        == findings
    )


def test_quality_cpd_branch_filter(store: Store, clinic: dict[str, int]) -> None:
    from pawkeeper.quality import run_quality

    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    set_cpd_requirement(store, actor=ACTOR, role="veterinarian", year=2025, target_hours="35")
    north = run_quality(
        store, as_of="2026-06-01T12:00:00Z", checks=["cpd_shortfall_previous_year"], branch="NORTH"
    )
    assert north["findings"] == []
    main = run_quality(
        store, as_of="2026-06-01T12:00:00Z", checks=["cpd_shortfall_previous_year"], branch="MAIN"
    )
    assert len(main["findings"]) == 1


def test_strict_mode_permissions(store: Store, clinic: dict[str, int]) -> None:
    create_actor(store, actor=ACTOR, name="boss", role="admin")
    create_actor(store, actor=ACTOR, name="mgr", role="manager")
    create_actor(store, actor=ACTOR, name="grace", role="veterinarian")
    set_strict_actor(store, actor="boss", enabled=True)
    # Registration and targets are manager work; CPD recording is not.
    with pytest.raises(PermissionDeniedError, match="cannot run 'registration add'"):
        authorize(store, actor="grace", command="registration", action="add")
    authorize(store, actor="mgr", command="registration", action="add")
    authorize(store, actor="grace", command="cpd", action="record")
    with pytest.raises(PermissionDeniedError, match="cannot run 'cpd requirement-set'"):
        authorize(store, actor="grace", command="cpd", action="requirement-set")
    authorize(store, actor="grace", command="cpd", action="summary")


def test_export_health_and_migration_41(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    registration(store, clinic["veterinarian_id"])
    cpd(store, clinic["veterinarian_id"])
    set_cpd_requirement(store, actor=ACTOR, role="veterinarian", year=2026, target_hours="35")
    assert store.schema_version == 46
    health = health_report(store)
    assert health["status"] == "ok"
    for table in ("staff_registrations", "cpd_records", "cpd_requirements"):
        assert health["counts"][table] == 1, table
    assert_export_only(store, tmp_path, ("staff_registrations", "cpd_records", "cpd_requirements"))
    path = tmp_path / "old.db"
    seed_legacy_owner(database_at_schema(path, 40))
    with Store(path) as upgraded:
        assert upgraded.schema_version == 46
        assert {"staff_registrations", "cpd_records", "cpd_requirements"} <= table_names(upgraded)
        # CHECKs mirror the domain rules even for raw writes.
        create_staff(
            upgraded,
            actor=ACTOR,
            full_name="Grace Hopper",
            role="veterinarian",
            email="grace@example.com",
        )
        with pytest.raises(Exception, match="CHECK"):
            raw_sql(
                upgraded,
                "INSERT INTO cpd_records (staff_id, title, provider, completed_on,"
                " hours_tenths, category, created_by, created_at)"
                " VALUES (1, 'x', 'y', '2026-01-01', 0, 'clinical', 'a', 't')",
            )


@pytest.mark.skipif(sys.platform == "win32", reason="shlex.split corrupts Windows paths")
def test_cpd_flow_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = seeded_cli_db(tmp_path)

    def run(command: str) -> Any:
        return ok_json_as(db, ACTOR, capsys, *shlex.split(command))

    row = run(
        "registration add --staff-id 1 --body 'Veterinary Council' --number VC-1001"
        " --registered-on 2024-01-01 --renews-on 2026-01-01"
    )
    assert row["id"] == 1 and row["status"] == "active"
    assert run("registration overdue --as-of 2026-06-01")[0]["days_overdue"] == 151
    assert run("registration renew 1 --renews-on 2028-01-01")["renews_on"] == "2028-01-01"
    assert run("registration show 1")["registration_number"] == "VC-1001"
    assert len(run("registration list --status active")) == 1
    assert run("registration branch-summary --as-of 2026-06-01")[0]["active"] == 1
    assert (
        run("registration expiring --as-of 2027-12-01 --within-days 90")[0]["days_until_renewal"]
        == 31
    )
    run("cpd requirement-set --role veterinarian --year 2026 --target-hours 35")
    record = run(
        "cpd record --staff-id 1 --title 'Anaesthesia update' --provider 'CPD College'"
        " --completed-on 2026-03-01 --hours 7.5 --category clinical"
        " --evidence-reference CERT-9"
    )
    assert record["hours"] == "7.5"
    assert run("cpd show 1")["title"] == "Anaesthesia update"
    assert len(run("cpd list --year 2026")) == 1
    assert run("cpd requirement-list --year 2026")[0]["target_hours"] == "35"
    assert run("cpd summary --year 2026")[0]["shortfall_hours"] == "27.5"
    assert run("cpd shortfall --year 2026")[0]["staff_name"] == "Grace"
    assert run("cpd category-summary --year 2026")[0]["category"] == "clinical"
    code, err = err_cli_as(db, ACTOR, capsys, "registration", "show", "9999")
    assert code == 1 and "does not exist" in err
    code, err = err_cli_as(
        db,
        ACTOR,
        capsys,
        "cpd",
        "record",
        "--staff-id",
        "1",
        "--title",
        "x",
        "--provider",
        "y",
        "--completed-on",
        "2026-03-01",
        "--hours",
        "7.55",
        "--category",
        "clinical",
    )
    assert code == 2 and "decimal places" in err
