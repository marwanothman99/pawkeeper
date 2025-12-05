"""Diagnostic imaging: lifecycle, critical reports, reporting, CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.conftest import (
    ACTOR,
    assert_export_only,
    database_at_schema,
    ok_json_as,
    quality_findings,
    raw_sql,
    seed_legacy_owner,
    table_names,
)

from vetora import imaging, imaging_reporting, imaging_reports
from vetora.branches import create_branch, deactivate_branch
from vetora.clinical import open_visit
from vetora.death import record_death
from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from vetora.health import health_report
from vetora.registry import create_animal, create_staff
from vetora.results_imaging import (
    BranchImagingSummary,
    CriticalUncommunicated,
    ImagingMeasurement,
    ImagingReport,
    ImagingStudy,
    ImagingTurnaround,
    ModalityImagingSummary,
    OverdueImagingStudy,
)
from vetora.store import Store

REQUESTED = "2026-01-05T09:00:00Z"


def request(store: Store, clinic: dict[str, int], **overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "modality": "radiography",
        "body_region": "thorax",
        "indication": "persistent cough",
        "requested_by": clinic["veterinarian_id"],
        "requested_at": REQUESTED,
        "fee": "120.00",
    }
    values.update(overrides)
    return imaging.request_study(store, **values)  # type: ignore[arg-type]


def performed(store: Store, clinic: dict[str, int], **overrides: object) -> dict[str, object]:
    study = request(store, clinic, **overrides)
    return imaging.perform_study(
        store,
        actor=ACTOR,
        study_id=int(study["id"]),
        performed_by=clinic["nurse_id"],
        performed_at="2026-01-05T11:00:00Z",
    )


def report(
    store: Store, clinic: dict[str, int], study_id: int, **overrides: object
) -> dict[str, object]:
    values: dict[str, object] = {
        "actor": ACTOR,
        "study_id": study_id,
        "reporter_id": clinic["veterinarian_id"],
        "findings": "soft tissue mass, left caudal lobe",
        "impression": "neoplasia cannot be excluded",
        "reported_at": "2026-01-05T15:00:00Z",
    }
    values.update(overrides)
    return imaging_reports.report_study(store, **values)  # type: ignore[arg-type]


def test_study_lifecycle_and_critical_close_gate(store: Store, clinic: dict[str, int]) -> None:
    study = request(store, clinic, priority="urgent")
    assert set(study) == set(ImagingStudy.__annotations__)
    assert study["status"] == "requested" and study["fee"] == "120.00"
    assert study["branch_code"] == "MAIN" and study["critical"] is False
    assert study["report_id"] is None and study["measurement_count"] == 0
    study_id = int(study["id"])
    with pytest.raises(InvalidStateError, match="cannot become reported"):
        report(store, clinic, study_id)
    with pytest.raises(ValidationError, match="before the request"):
        imaging.schedule_study(
            store, actor=ACTOR, study_id=study_id, scheduled_at="2026-01-05T08:00:00Z"
        )
    scheduled = imaging.schedule_study(
        store, actor=ACTOR, study_id=study_id, scheduled_at="2026-01-05T10:30:00Z"
    )
    assert scheduled["status"] == "scheduled"
    # Rescheduling keeps the study scheduled with the new stamp.
    imaging.schedule_study(
        store, actor=ACTOR, study_id=study_id, scheduled_at="2026-01-05T11:00:00Z"
    )
    with pytest.raises(ValidationError, match="before the request"):
        imaging.perform_study(
            store,
            actor=ACTOR,
            study_id=study_id,
            performed_by=clinic["nurse_id"],
            performed_at="2026-01-05T08:30:00Z",
        )
    done = imaging.perform_study(
        store,
        actor=ACTOR,
        study_id=study_id,
        performed_by=clinic["nurse_id"],
        performed_at="2026-01-05T11:15:00Z",
    )
    assert done["status"] == "performed" and done["performed_by_name"] == "Alan Turing"
    with pytest.raises(InvalidStateError, match="cannot become cancelled"):
        imaging.cancel_study(store, actor=ACTOR, study_id=study_id, reason="too late")
    measurement = imaging_reports.add_measurement(
        store,
        actor=ACTOR,
        study_id=study_id,
        label="mass diameter",
        value=31.5,
        unit="mm",
        recorded_by=clinic["nurse_id"],
        recorded_at="2026-01-05T11:30:00Z",
    )
    assert set(measurement) == set(ImagingMeasurement.__annotations__)
    with pytest.raises(ConflictError, match="already exists"):
        imaging_reports.add_measurement(
            store,
            actor=ACTOR,
            study_id=study_id,
            label="mass diameter",
            value=30.0,
            unit="mm",
            recorded_by=clinic["nurse_id"],
        )
    with pytest.raises(ValidationError, match="positive finite"):
        imaging_reports.add_measurement(
            store,
            actor=ACTOR,
            study_id=study_id,
            label="other",
            value=-1.0,
            unit="mm",
            recorded_by=clinic["nurse_id"],
        )
    with pytest.raises(ValidationError, match="not a veterinarian"):
        report(store, clinic, study_id, reporter_id=clinic["nurse_id"])
    with pytest.raises(ValidationError, match="before the study was performed"):
        report(store, clinic, study_id, reported_at="2026-01-05T10:00:00Z")
    written = report(store, clinic, study_id, critical=True, recommendation="CT staging")
    assert set(written) == set(ImagingReport.__annotations__)
    assert written["critical"] is True
    with pytest.raises(InvalidStateError, match="cannot become reported"):
        report(store, clinic, study_id)
    with pytest.raises(InvalidStateError, match="not.*been communicated"):
        imaging_reports.close_study(store, actor=ACTOR, study_id=study_id)
    with pytest.raises(ValidationError, match="before the report"):
        imaging_reports.communicate_critical(
            store,
            actor=ACTOR,
            study_id=study_id,
            communicated_to="Ada Lovelace",
            communicated_at="2026-01-05T14:00:00Z",
        )
    told = imaging_reports.communicate_critical(
        store,
        actor=ACTOR,
        study_id=study_id,
        communicated_to="Ada Lovelace",
        communicated_at="2026-01-05T16:00:00Z",
    )
    assert told["critical_communicated_to"] == "Ada Lovelace"
    with pytest.raises(InvalidStateError, match="already.*communicated"):
        imaging_reports.communicate_critical(
            store, actor=ACTOR, study_id=study_id, communicated_to="Ada Lovelace"
        )
    closed = imaging_reports.close_study(store, actor=ACTOR, study_id=study_id)
    assert closed["status"] == "closed" and closed["critical_communicated"] is True
    assert closed["measurement_count"] == 1
    with pytest.raises(InvalidStateError, match="performed, unclosed"):
        imaging_reports.add_measurement(
            store,
            actor=ACTOR,
            study_id=study_id,
            label="late",
            value=1.0,
            unit="mm",
            recorded_by=clinic["nurse_id"],
        )
    detail = imaging_reports.study_detail(store, study_id)
    assert detail["report"] is not None and len(detail["measurements"]) == 1
    actions = [
        row[0]
        for row in store.connection.execute(
            "SELECT action FROM audit_log WHERE entity = 'imaging_study' ORDER BY id"
        )
    ]
    assert actions == [
        "request",
        "schedule",
        "schedule",
        "perform",
        "measure",
        "report",
        "communicate",
        "close",
    ]


def test_request_guards(store: Store, clinic: dict[str, int]) -> None:
    with pytest.raises(ValidationError, match="modality"):
        request(store, clinic, modality="pet")
    with pytest.raises(ValidationError, match="body region"):
        request(store, clinic, body_region="tail")
    with pytest.raises(ValidationError, match="sedation notes"):
        request(store, clinic, sedation_type="sedation")
    with pytest.raises(ValidationError, match="sedation notes"):
        request(store, clinic, sedation_notes="anaesthesia record 7")
    sedated = request(
        store,
        clinic,
        sedation_type="general_anaesthesia",
        sedation_notes="anaesthesia record 7",
    )
    assert sedated["sedation_type"] == "general_anaesthesia"
    with pytest.raises(ValidationError, match="external provider"):
        request(store, clinic, external_referral=True)
    with pytest.raises(ValidationError, match="external provider"):
        request(store, clinic, external_provider="City Imaging")
    external = request(
        store, clinic, modality="mri", external_referral=True, external_provider="City Imaging"
    )
    assert external["external_referral"] is True
    with pytest.raises(ValidationError, match="fee"):
        request(store, clinic, fee="12.345")
    inactive = create_staff(
        store,
        actor=ACTOR,
        full_name="Former Vet",
        role="veterinarian",
        email="former@example.com",
        active=False,
    )
    with pytest.raises(InvalidStateError, match="inactive"):
        request(store, clinic, requested_by=inactive["id"])
    with pytest.raises(NotFoundError, match="imaging study 999"):
        imaging.get_study(store, 999)
    # A deceased animal refuses new requests; cancelling needs a reason
    # and only works before performance.
    other = create_animal(
        store, actor=ACTOR, owner_id=clinic["owner_id"], name="Miso", species="cat"
    )
    record_death(
        store,
        actor=ACTOR,
        animal_id=int(other["id"]),
        manner="natural",
        died_at="2026-01-04T08:00:00Z",
        recorded_by=clinic["veterinarian_id"],
    )
    with pytest.raises(InvalidStateError, match="deceased"):
        request(store, clinic, animal_id=other["id"])
    study = request(store, clinic, modality="ultrasound", body_region="abdomen")
    with pytest.raises(ValidationError, match="cancel reason"):
        imaging.cancel_study(store, actor=ACTOR, study_id=int(study["id"]), reason="  ")
    cancelled = imaging.cancel_study(
        store,
        actor=ACTOR,
        study_id=int(study["id"]),
        reason="owner declined",
        cancelled_at="2026-01-05T10:00:00Z",
    )
    assert cancelled["status"] == "cancelled" and cancelled["cancel_reason"] == "owner declined"
    with pytest.raises(InvalidStateError, match="final"):
        imaging.perform_study(
            store, actor=ACTOR, study_id=int(study["id"]), performed_by=clinic["nurse_id"]
        )
    # Urgent studies list before routine ones.
    urgent = request(store, clinic, modality="ct", priority="urgent")
    listed = imaging.list_studies(store, animal_id=clinic["animal_id"])
    assert listed[0]["id"] == urgent["id"]
    assert [row["id"] for row in imaging.list_studies(store, modality="ct")] == [urgent["id"]]
    assert imaging.list_studies(store, status="closed") == []


def test_communicate_requires_critical_report(store: Store, clinic: dict[str, int]) -> None:
    study = performed(store, clinic)
    with pytest.raises(InvalidStateError, match="no report"):
        imaging_reports.communicate_critical(
            store, actor=ACTOR, study_id=int(study["id"]), communicated_to="Ada"
        )
    report(store, clinic, int(study["id"]))
    with pytest.raises(InvalidStateError, match="not critical"):
        imaging_reports.communicate_critical(
            store, actor=ACTOR, study_id=int(study["id"]), communicated_to="Ada"
        )
    closed = imaging_reports.close_study(store, actor=ACTOR, study_id=int(study["id"]))
    assert closed["status"] == "closed"


def test_reporting_turnaround_overdue_and_summaries(store: Store, clinic: dict[str, int]) -> None:
    # Ultrasound turnaround: request->performed 60/180/120 minutes,
    # performed->reported 120/60 minutes; third study unreported.
    stamps = [
        ("2026-01-05T09:00:00Z", "2026-01-05T10:00:00Z", "2026-01-05T12:00:00Z"),
        ("2026-01-06T09:00:00Z", "2026-01-06T12:00:00Z", "2026-01-06T13:00:00Z"),
        ("2026-01-07T09:00:00Z", "2026-01-07T11:00:00Z", None),
    ]
    ids = []
    for requested_at, performed_at, reported_at in stamps:
        study = request(
            store,
            clinic,
            modality="ultrasound",
            body_region="abdomen",
            requested_at=requested_at,
            fee="50.00",
        )
        imaging.perform_study(
            store,
            actor=ACTOR,
            study_id=int(study["id"]),
            performed_by=clinic["nurse_id"],
            performed_at=performed_at,
        )
        if reported_at is not None:
            report(
                store,
                clinic,
                int(study["id"]),
                reported_at=reported_at,
                critical=reported_at.startswith("2026-01-05"),
            )
        ids.append(int(study["id"]))
    turnaround = imaging_reporting.turnaround(store)
    assert [row["modality"] for row in turnaround] == list(imaging.MODALITIES)
    ultrasound = turnaround[1]
    assert set(ultrasound) == set(ImagingTurnaround.__annotations__)
    assert ultrasound["studies"] == 3 and ultrasound["performed"] == 3
    assert ultrasound["reported"] == 2
    assert ultrasound["avg_request_to_performed_minutes"] == 120.0
    assert ultrasound["median_request_to_performed_minutes"] == 120.0
    assert ultrasound["avg_performed_to_reported_minutes"] == 90.0
    assert ultrasound["median_performed_to_reported_minutes"] == 90.0
    assert turnaround[0]["studies"] == 0
    assert turnaround[0]["avg_request_to_performed_minutes"] is None
    scoped = imaging_reporting.turnaround(store, from_date="2026-01-06", to_date="2026-01-06")
    assert scoped[1]["studies"] == 1
    assert scoped[1]["median_request_to_performed_minutes"] == 180.0
    overdue = imaging_reporting.unreported_overdue(store, as_of="2026-01-12")
    assert [(row["id"], row["days_overdue"]) for row in overdue] == [(ids[2], 3)]
    assert set(overdue[0]) == set(OverdueImagingStudy.__annotations__)
    assert imaging_reporting.unreported_overdue(store, as_of="2026-01-09") == []
    critical = imaging_reporting.critical_uncommunicated(store, as_of="2026-01-12")
    assert [(row["id"], row["days_overdue"]) for row in critical] == [(ids[0], 7)]
    assert set(critical[0]) == set(CriticalUncommunicated.__annotations__)
    assert critical[0]["reporter_name"] == "Grace Hopper"
    modalities = imaging_reporting.modality_summary(store)
    assert set(modalities[1]) == set(ModalityImagingSummary.__annotations__)
    assert modalities[1]["studies"] == 3 and modalities[1]["performed"] == 1
    assert modalities[1]["reported"] == 2 and modalities[1]["critical_reports"] == 1
    assert modalities[1]["unreported"] == 1 and modalities[1]["fees"] == "150.00"
    assert modalities[0]["studies"] == 0 and modalities[0]["fees"] == "0.00"
    branches = imaging_reporting.branch_summary(store)
    assert set(branches[0]) == set(BranchImagingSummary.__annotations__)
    assert branches[0]["branch_code"] == "MAIN" and branches[0]["studies"] == 3
    with pytest.raises(ValidationError, match="days"):
        imaging_reporting.unreported_overdue(store, days=366)


def test_quality_checks_and_branch_blocker(store: Store, clinic: dict[str, int]) -> None:
    study = performed(store, clinic)
    findings = quality_findings(store, "imaging_unreported_overdue")
    assert [f["entity_id"] for f in findings] == [study["id"]]
    report(store, clinic, int(study["id"]), critical=True)
    assert quality_findings(store, "imaging_unreported_overdue") == []
    critical = quality_findings(store, "imaging_critical_uncommunicated")
    assert [f["entity_id"] for f in critical] == [study["id"]]
    assert critical[0]["severity"] == "error"
    # A visit link for another animal can only be written raw: the
    # domain checks the visit belongs to the study's animal.
    other = create_animal(
        store, actor=ACTOR, owner_id=clinic["owner_id"], name="Miso", species="cat"
    )
    visit = open_visit(
        store,
        actor=ACTOR,
        animal_id=int(other["id"]),
        veterinarian_id=clinic["veterinarian_id"],
        started_at=REQUESTED,
        presenting_complaint="checkup",
    )
    raw_sql(
        store, "UPDATE imaging_studies SET visit_id = ? WHERE id = ?", (visit["id"], study["id"])
    )
    mismatch = quality_findings(store, "imaging_visit_mismatch")
    assert [f["entity_id"] for f in mismatch] == [study["id"]]
    # Open imaging work blocks branch deactivation.
    branch = create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    north_study = request(store, clinic, branch="NORTH", modality="ct")
    with pytest.raises(InvalidStateError, match="open imaging"):
        deactivate_branch(store, actor=ACTOR, ref="NORTH")
    imaging.cancel_study(
        store, actor=ACTOR, study_id=int(north_study["id"]), reason="moved to main"
    )
    assert deactivate_branch(store, actor=ACTOR, ref="NORTH")["status"] == "inactive"
    assert branch["code"] == "NORTH"


def test_export_health_and_migration_36(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    study = performed(store, clinic)
    imaging_reports.add_measurement(
        store,
        actor=ACTOR,
        study_id=int(study["id"]),
        label="heart width",
        value=42.5,
        unit="mm",
        recorded_by=clinic["nurse_id"],
        recorded_at="2026-01-05T11:30:00Z",
    )
    report(store, clinic, int(study["id"]))
    assert store.schema_version == 36
    health = health_report(store)
    assert health["status"] == "ok"
    assert health["counts"]["imaging_studies"] == 1
    assert health["counts"]["imaging_reports"] == 1
    assert health["counts"]["imaging_measurements"] == 1
    assert_export_only(
        store, tmp_path, ("imaging_studies", "imaging_reports", "imaging_measurements")
    )
    path = tmp_path / "old.db"
    seed_legacy_owner(database_at_schema(path, 35))
    with Store(path) as upgraded:
        assert upgraded.schema_version == 36
        assert {
            "imaging_studies",
            "imaging_reports",
            "imaging_measurements",
        } <= table_names(upgraded)
        # The recreated invoice_totals view derives status on upgrade.
        columns = [
            row[1] for row in upgraded.connection.execute("PRAGMA table_info(invoice_totals)")
        ]
        assert "status" in columns and "stored_status" not in columns


def test_imaging_flow_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from tests.conftest import seed_cli_clinic

    db = tmp_path / "clinic.db"
    seed_cli_clinic(db)

    def run(*argv: str) -> object:
        return ok_json_as(db, ACTOR, capsys, *argv)

    study = run(
        "imaging",
        "request",
        "--animal-id",
        "1",
        "--modality",
        "ultrasound",
        "--body-region",
        "abdomen",
        "--indication",
        "vomiting",
        "--requested-by",
        "1",
        "--requested-at",
        REQUESTED,
        "--fee",
        "85.00",
    )
    assert study["id"] == 1 and study["status"] == "requested"  # type: ignore[index]
    assert (
        run("imaging", "schedule", "1", "--scheduled-at", "2026-01-05T10:00:00Z")[
            "status"  # type: ignore[index]
        ]
        == "scheduled"
    )
    run(
        "imaging",
        "perform",
        "1",
        "--performed-by",
        "1",
        "--performed-at",
        "2026-01-05T10:30:00Z",
    )
    run(
        "imaging",
        "measure",
        "1",
        "--label",
        "spleen width",
        "--value",
        "18.5",
        "--unit",
        "mm",
        "--recorded-by",
        "1",
        "--recorded-at",
        "2026-01-05T10:45:00Z",
    )
    written = run(
        "imaging",
        "report",
        "1",
        "--reporter-id",
        "1",
        "--findings",
        "splenic mass",
        "--impression",
        "haemangiosarcoma cannot be excluded",
        "--critical",
        "--reported-at",
        "2026-01-05T13:00:00Z",
    )
    assert written["critical"] is True  # type: ignore[index]
    critical = run("imaging", "critical-uncommunicated", "--as-of", "2026-01-06")
    assert [row["id"] for row in critical] == [1]  # type: ignore[union-attr]
    run(
        "imaging",
        "communicate",
        "1",
        "--communicated-to",
        "Ada Lovelace",
        "--communicated-at",
        "2026-01-05T14:00:00Z",
    )
    assert run("imaging", "close", "1")["status"] == "closed"  # type: ignore[index]
    detail = run("imaging", "show", "1")
    assert detail["study"]["status"] == "closed"  # type: ignore[index]
    assert len(detail["measurements"]) == 1  # type: ignore[index]
    assert run("imaging", "list", "--status", "closed")[0]["id"] == 1  # type: ignore[index]
    assert run("imaging", "unreported-overdue", "--as-of", "2026-01-20") == []
    turnaround = run("imaging", "turnaround")
    ultrasound = next(row for row in turnaround if row["modality"] == "ultrasound")  # type: ignore[union-attr]
    assert ultrasound["avg_request_to_performed_minutes"] == 90.0
    assert run("imaging", "modality-summary")[1]["studies"] == 1  # type: ignore[index]
    assert run("imaging", "branch-summary")[0]["studies"] == 1  # type: ignore[index]
    exported = tmp_path / "studies.json"
    run("export", "imaging_studies", "--format", "json", "--out", str(exported))
    assert json.loads(exported.read_text(encoding="utf-8"))[0]["modality"] == "ultrasound"
