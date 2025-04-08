"""Dental charts, tooth findings, treatment plans and reporting."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from conftest import (
    ACTOR,
    advance_surgery,
    assert_export_only,
    complete_surgery_checklist,
    create_inactive_veterinarian,
    create_second_animal,
    database_at_schema,
    err_cli_as,
    ok_json_as,
    schedule_surgery_case,
    seed_cli_clinic,
)
from vetora.clinical import open_visit
from vetora.dental import (
    add_tooth_finding,
    create_dental_chart,
    dental_chart_detail,
    get_dental_chart,
    list_dental_charts,
    list_tooth_findings,
)
from vetora.dental_reporting import dental_summary, overdue_dental_treatments
from vetora.dental_treatments import (
    change_dental_treatment_status,
    get_dental_treatment,
    list_dental_treatments,
    plan_dental_treatment,
)
from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from vetora.health import health_report
from vetora.prices import create_price_item, deactivate_price_item
from vetora.results_dental import (
    DentalChart,
    DentalChartDetail,
    DentalSummary,
    DentalTreatment,
    OverdueDentalTreatment,
    ToothFinding,
)
from vetora.store import Store
from vetora.surgery import update_checklist
from vetora.surgery_lifecycle import discharge_case


def make_chart(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    chart_values: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "examined_by": clinic["veterinarian_id"],
        "examined_on": "2026-02-01",
        "overall_grade": 2,
        **overrides,
    }
    return dict(create_dental_chart(store, **chart_values))


def chart_finding(
    store: Store, chart_id: int, tooth_code: str, finding: str, severity: int = 0, **kw: Any
) -> dict[str, Any]:
    finding_row = add_tooth_finding(
        store,
        actor=ACTOR,
        chart_id=chart_id,
        tooth_code=tooth_code,
        finding=finding,
        severity=severity,
        **kw,
    )
    return dict(finding_row)


def make_treatment(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    treatment_values: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "procedure": "scale",
        "planned_on": "2026-02-10",
        **overrides,
    }
    return dict(plan_dental_treatment(store, **treatment_values))


def move(store: Store, treatment_id: int, new_status: str, **kw: Any) -> dict[str, Any]:
    return dict(
        change_dental_treatment_status(
            store, actor=ACTOR, treatment_id=treatment_id, new_status=new_status, **kw
        )
    )


def finish(
    store: Store, treatment_id: int, performed_by: int | None, **overrides: Any
) -> dict[str, Any]:
    """Mark a treatment done on 2026-02-10 unless told otherwise."""
    values: dict[str, Any] = {"done_on": "2026-02-10", **overrides}
    return move(store, treatment_id, "done", performed_by=performed_by, **values)


def discharged_case(
    store: Store, theatre: dict[str, int], *, animal_id: int, starts_at: str
) -> int:
    case = schedule_surgery_case(store, theatre, animal_id=animal_id, starts_at=starts_at)
    case_id = int(case["id"])  # type: ignore[arg-type]
    complete_surgery_checklist(store, case_id)
    update_checklist(store, actor=ACTOR, case_id=case_id, weight_grams=4000)
    advance_surgery(store, case_id, "admitted", "anaesthetised", "in_progress", "recovery")
    discharge_case(store, actor=ACTOR, case_id=case_id, instructions="soft food")
    return case_id


def test_chart_creation_rules(store: Store, clinic: dict[str, int]) -> None:
    chart = make_chart(store, clinic, notes="  tartar on canines  ")
    assert chart["animal_name"] == "Biscuit" and chart["examined_by_name"] == "Grace Hopper"
    assert chart["notes"] == "tartar on canines" and chart["visit_id"] is None
    assert [c["id"] for c in list_dental_charts(store, animal_id=clinic["animal_id"])] == [1]
    assert list_dental_charts(store, examined_by=clinic["nurse_id"]) == []
    for overrides in (
        {"overall_grade": -1},
        {"overall_grade": 5},
        {"overall_grade": True},
        {"examined_on": "2999-01-01"},
        {"examined_on": "01/02/2026"},
        {"actor": " "},
    ):
        with pytest.raises(ValidationError):
            make_chart(store, clinic, **overrides)
    with pytest.raises(ValidationError, match="not a veterinarian"):
        make_chart(store, clinic, examined_by=clinic["nurse_id"])
    inactive = create_inactive_veterinarian(store)
    with pytest.raises(InvalidStateError, match="inactive"):
        make_chart(store, clinic, examined_by=inactive["id"])
    with pytest.raises(NotFoundError, match="animal 999"):
        make_chart(store, clinic, animal_id=999)
    with pytest.raises(NotFoundError, match="dental chart 999"):
        get_dental_chart(store, 999)
    with pytest.raises(ValidationError, match="limit"):
        list_dental_charts(store, limit=0)


def test_chart_visit_must_be_same_animal(store: Store, clinic: dict[str, int]) -> None:
    visit = open_visit(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=clinic["veterinarian_id"],
        started_at="2026-02-01T10:00:00Z",
        presenting_complaint="dental check",
    )
    assert make_chart(store, clinic, visit_id=visit["id"])["visit_id"] == visit["id"]
    other = create_second_animal(store, clinic)
    with pytest.raises(ValidationError, match="different animal"):
        make_chart(store, clinic, animal_id=other["id"], visit_id=visit["id"])
    with pytest.raises(NotFoundError, match="visit 999"):
        make_chart(store, clinic, visit_id=999)


@pytest.mark.parametrize("code", ["100", "412", "500", "099", "10a", "1044", "  ", ""])
def test_tooth_code_validation(store: Store, clinic: dict[str, int], code: str) -> None:
    chart = make_chart(store, clinic)
    with pytest.raises(ValidationError, match="Triadan"):
        chart_finding(store, chart["id"], code, "healthy")


def test_findings_grade_consistency_and_duplicates(store: Store, clinic: dict[str, int]) -> None:
    chart = make_chart(store, clinic, overall_grade=2)
    finding = chart_finding(store, chart["id"], "104", "tartar", 2, note="heavy")
    assert finding["tooth_code"] == "104" and finding["created_by"] == ACTOR
    chart_finding(store, chart["id"], "101", "healthy")
    chart_finding(store, chart["id"], "411", "missing")
    # One finding per tooth: a missing tooth cannot also be fractured here.
    with pytest.raises(ConflictError, match="already has a finding"):
        chart_finding(store, chart["id"], "411", "fracture", 1)
    # Severity may not exceed the chart's overall grade.
    with pytest.raises(ValidationError, match="exceeds chart"):
        chart_finding(store, chart["id"], "204", "periodontal", 3)
    for finding_name, severity in (("healthy", 1), ("missing", 2), ("plaque", 0), ("plaque", 4)):
        with pytest.raises(ValidationError):
            chart_finding(store, chart["id"], "204", finding_name, severity)
    with pytest.raises(ValidationError, match="finding must be one of"):
        chart_finding(store, chart["id"], "204", "wobbly")
    with pytest.raises(NotFoundError, match="dental chart 999"):
        chart_finding(store, 999, "204", "healthy")
    detail = dental_chart_detail(store, chart["id"])
    assert [f["tooth_code"] for f in detail["findings"]] == ["101", "104", "411"]
    assert list_tooth_findings(store, chart_id=chart["id"]) == detail["findings"]
    # The grade may sit above every finding: it judges the whole mouth.
    severe = make_chart(store, clinic, examined_on="2026-03-01", overall_grade=4)
    chart_finding(store, severe["id"], "309", "periodontal", 3)
    assert [c["id"] for c in list_dental_charts(store)] == [severe["id"], chart["id"]]


def test_treatment_planning_rules(store: Store, clinic: dict[str, int]) -> None:
    chart = make_chart(store, clinic)
    create_price_item(store, actor=ACTOR, code="DENTAL-SCALE", name="Scale", unit_price="80.00")
    treatment = make_treatment(
        store, clinic, chart_id=chart["id"], tooth_code="104", price_code="dental-scale"
    )
    assert treatment["status"] == "planned" and treatment["price_code"] == "DENTAL-SCALE"
    assert treatment["performed_by"] is None and treatment["done_on"] is None
    other = create_second_animal(store, clinic)
    with pytest.raises(ValidationError, match="different animal"):
        make_treatment(store, clinic, animal_id=other["id"], chart_id=chart["id"])
    with pytest.raises(ValidationError, match="procedure must be one of"):
        make_treatment(store, clinic, procedure="braces")
    with pytest.raises(ValidationError, match="Triadan"):
        make_treatment(store, clinic, tooth_code="999")
    with pytest.raises(NotFoundError, match="price code NOPE"):
        make_treatment(store, clinic, price_code="NOPE")
    deactivate_price_item(store, actor=ACTOR, code="DENTAL-SCALE")
    with pytest.raises(InvalidStateError, match="inactive"):
        make_treatment(store, clinic, price_code="DENTAL-SCALE")
    assert [t["id"] for t in list_dental_treatments(store, status="planned")] == [1]
    assert list_dental_treatments(store, procedure="extraction") == []
    with pytest.raises(ValidationError):
        list_dental_treatments(store, status="pending")
    with pytest.raises(NotFoundError, match="dental treatment 999"):
        get_dental_treatment(store, 999)


def test_treatment_transitions(store: Store, clinic: dict[str, int]) -> None:
    treatment = make_treatment(store, clinic)
    scheduled = move(store, treatment["id"], "scheduled", planned_on="2026-02-12")
    assert scheduled["status"] == "scheduled" and scheduled["planned_on"] == "2026-02-12"
    with pytest.raises(InvalidStateError, match="cannot become planned"):
        move(store, treatment["id"], "planned")
    with pytest.raises(ValidationError, match="performed-by"):
        move(store, treatment["id"], "done")
    with pytest.raises(ValidationError, match="not a veterinarian"):
        finish(store, treatment["id"], clinic["nurse_id"])
    with pytest.raises(ValidationError, match="future"):
        finish(store, treatment["id"], clinic["veterinarian_id"], done_on="2999-01-01")
    done = finish(store, treatment["id"], clinic["veterinarian_id"], done_on="2026-02-12")
    assert done["status"] == "done" and done["performed_by_name"] == "Grace Hopper"
    assert done["anaesthesia_case_id"] is None
    with pytest.raises(InvalidStateError, match="final"):
        move(store, treatment["id"], "cancelled")
    second = make_treatment(store, clinic, procedure="polish", planned_on="2026-02-15")
    cancelled = move(store, second["id"], "cancelled")
    assert cancelled["status"] == "cancelled" and cancelled["done_on"] is None
    with pytest.raises(InvalidStateError, match="final"):
        finish(store, second["id"], clinic["veterinarian_id"])
    with pytest.raises(ValidationError, match="status must be one of"):
        move(store, second["id"], "pending")


def test_anaesthesia_gating(store: Store, theatre: dict[str, int]) -> None:
    extraction = make_treatment(store, theatre, procedure="extraction", tooth_code="104")
    with pytest.raises(ValidationError, match="general anaesthesia"):
        finish(store, extraction["id"], theatre["veterinarian_id"])
    pending = schedule_surgery_case(store, theatre, starts_at="2026-02-03T09:00:00Z")
    with pytest.raises(InvalidStateError, match="discharged"):
        finish(
            store,
            extraction["id"],
            theatre["veterinarian_id"],
            anaesthesia_case_id=int(pending["id"]),  # type: ignore[arg-type]
        )
    other = create_second_animal(store, theatre)
    other_case = discharged_case(
        store,
        theatre,
        animal_id=int(other["id"]),
        starts_at="2026-02-04T09:00:00Z",  # type: ignore[arg-type]
    )
    with pytest.raises(ValidationError, match="different animal"):
        finish(store, extraction["id"], theatre["veterinarian_id"], anaesthesia_case_id=other_case)
    with pytest.raises(NotFoundError, match="surgery case 999"):
        finish(store, extraction["id"], theatre["veterinarian_id"], anaesthesia_case_id=999)
    own_case = discharged_case(
        store, theatre, animal_id=theatre["animal_id"], starts_at="2026-02-05T09:00:00Z"
    )
    done = finish(store, extraction["id"], theatre["veterinarian_id"], anaesthesia_case_id=own_case)
    assert done["status"] == "done" and done["anaesthesia_case_id"] == own_case
    for procedure in ("root_canal", "crown"):
        gated = make_treatment(store, theatre, procedure=procedure)
        with pytest.raises(ValidationError, match="general anaesthesia"):
            finish(store, gated["id"], theatre["veterinarian_id"])


def test_overdue_and_summary_math(store: Store, clinic: dict[str, int]) -> None:
    old = make_chart(store, clinic, examined_on="2026-01-01", overall_grade=1)
    chart_finding(store, old["id"], "104", "plaque", 1)
    latest = make_chart(store, clinic, examined_on="2026-02-01", overall_grade=3)
    for tooth, finding, severity in (
        ("104", "tartar", 2),
        ("204", "tartar", 3),
        ("304", "gingivitis", 1),
        ("404", "missing", 0),
    ):
        chart_finding(store, latest["id"], tooth, finding, severity)
    overdue_one = make_treatment(store, clinic, planned_on="2026-02-10")
    make_treatment(store, clinic, procedure="polish", planned_on="2026-02-20")
    scheduled = make_treatment(store, clinic, procedure="filling", planned_on="2026-02-05")
    move(store, scheduled["id"], "scheduled")
    done = make_treatment(store, clinic, procedure="other", planned_on="2026-01-20")
    finish(store, done["id"], clinic["veterinarian_id"], done_on="2026-01-21")
    cancelled = make_treatment(store, clinic, procedure="other", planned_on="2026-01-15")
    move(store, cancelled["id"], "cancelled")
    overdue = overdue_dental_treatments(store, as_of="2026-02-15")
    assert [(row["id"], row["days_overdue"]) for row in overdue] == [
        (scheduled["id"], 10),
        (overdue_one["id"], 5),
    ]
    assert overdue_dental_treatments(store, as_of="2026-02-05") == []
    summary = dental_summary(store, animal_id=clinic["animal_id"], as_of="2026-02-15")
    assert summary["charts"] == 2 and summary["latest_chart"]["id"] == latest["id"]
    assert summary["teeth_charted"] == 4
    assert summary["finding_counts"] == {"gingivitis": 1, "missing": 1, "tartar": 2}
    assert summary["pending_treatments"] == 3
    assert summary["overdue_treatments"] == 2 and summary["done_treatments"] == 1
    other = create_second_animal(store, clinic)
    empty = dental_summary(store, animal_id=int(other["id"]), as_of="2026-02-15")  # type: ignore[arg-type]
    assert empty["latest_chart"] is None and empty["finding_counts"] == {}
    assert empty["charts"] == 0 and empty["pending_treatments"] == 0
    with pytest.raises(NotFoundError, match="animal 999"):
        dental_summary(store, animal_id=999)
    with pytest.raises(ValidationError, match="as of"):
        overdue_dental_treatments(store, as_of="15/02/2026")


def test_result_keys_export_and_health(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    chart = make_chart(store, clinic)
    finding = chart_finding(store, chart["id"], "104", "tartar", 2)
    treatment = make_treatment(store, clinic, planned_on="2026-02-10")
    assert set(chart) == set(DentalChart.__annotations__)
    assert set(finding) == set(ToothFinding.__annotations__)
    assert set(treatment) == set(DentalTreatment.__annotations__)
    assert set(dental_chart_detail(store, chart["id"])) == set(DentalChartDetail.__annotations__)
    overdue = overdue_dental_treatments(store, as_of="2026-02-15")
    assert set(overdue[0]) == set(OverdueDentalTreatment.__annotations__)
    summary = dental_summary(store, animal_id=clinic["animal_id"], as_of="2026-02-15")
    assert set(summary) == set(DentalSummary.__annotations__)
    assert_export_only(store, tmp_path, ("dental_charts", "tooth_findings", "dental_treatments"))
    counts = health_report(store)["counts"]
    assert counts["dental_charts"] == counts["tooth_findings"] == 1
    assert counts["dental_treatments"] == 1
    audited = {
        row[0]
        for row in store.connection.execute(
            "SELECT entity FROM audit_log WHERE entity LIKE 'dental%'"
            " OR entity = 'tooth_finding'"
        )
    }
    assert audited == {"dental_chart", "tooth_finding", "dental_treatment"}


def test_dental_cli_json_and_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    seed_cli_clinic(db)

    def run(*argv: str) -> Any:
        return ok_json_as(db, ACTOR, capsys, *argv)

    chart = run(
        "dental-chart",
        "add",
        "--animal-id",
        "1",
        "--examined-by",
        "1",
        "--examined-on",
        "2026-02-01",
        "--overall-grade",
        "2",
    )
    assert chart["overall_grade"] == 2
    run(
        "tooth-finding",
        "add",
        "--chart-id",
        "1",
        "--tooth-code",
        "104",
        "--finding",
        "tartar",
        "--severity",
        "2",
    )
    detail = run("dental-chart", "show", "1")
    assert detail["findings"][0]["finding"] == "tartar"
    run(
        "dental-treatment",
        "plan",
        "--animal-id",
        "1",
        "--chart-id",
        "1",
        "--tooth-code",
        "104",
        "--procedure",
        "scale",
        "--planned-on",
        "2026-02-10",
    )
    run("dental-treatment", "schedule", "1")
    done = run(
        "dental-treatment",
        "done",
        "1",
        "--performed-by",
        "1",
        "--done-on",
        "2026-02-10",
    )
    assert done["status"] == "done"
    summary = run(
        "dental-treatment",
        "summary",
        "--animal-id",
        "1",
        "--as-of",
        "2026-02-15",
    )
    assert summary["done_treatments"] == 1 and summary["finding_counts"] == {"tartar": 1}
    assert run("dental-chart", "list", "--animal-id", "1")
    assert run("tooth-finding", "list", "--chart-id", "1")
    assert run("dental-treatment", "list", "--status", "done")
    assert run("dental-treatment", "overdue", "--as-of", "2026-02-15") == []
    code, err = err_cli_as(
        db,
        ACTOR,
        capsys,
        "tooth-finding",
        "add",
        "--chart-id",
        "1",
        "--tooth-code",
        "999",
        "--finding",
        "healthy",
    )
    assert code == 2 and "Triadan" in err
    code, err = err_cli_as(db, ACTOR, capsys, "dental-chart", "show", "99")
    assert code == 1 and "does not exist" in err


def test_migration_27_upgrades_a_schema_26_database(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    connection = database_at_schema(path, 26)
    connection.execute(
        "INSERT INTO owners (id, full_name, email, created_at)"
        " VALUES (1, 'Ada', 'ada@example.com', '2026-01-01T00:00:00Z')"
    )
    connection.commit()
    connection.close()
    with Store(path) as upgraded:
        assert upgraded.schema_version == 28
        tables = {
            row[0]
            for row in upgraded.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
                " AND name LIKE 'dental%' OR name = 'tooth_findings'"
            )
        }
        assert tables == {"dental_charts", "dental_treatments", "tooth_findings"}
        owner = upgraded.connection.execute("SELECT full_name FROM owners WHERE id = 1").fetchone()
        assert owner[0] == "Ada"
        assert health_report(upgraded)["counts"]["dental_charts"] == 0
