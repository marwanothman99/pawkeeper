"""Travel health certification: rules, readiness, lifecycle, reports."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from pawkeeper.branches import create_branch
from pawkeeper.death import record_death
from pawkeeper.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from pawkeeper.health import health_report
from pawkeeper.registry import create_animal
from pawkeeper.results_travel import (
    BranchTravelSummary,
    CertificateReadiness,
    DestinationTravelSummary,
    TravelCertificate,
    TravelRule,
    VetTravelSummary,
)
from pawkeeper.store import Store
from pawkeeper.travel import (
    create_certificate,
    get_certificate,
    list_certificates,
    record_clinical_exam,
    record_tapeworm_treatment,
    update_certificate,
)
from pawkeeper.travel_lifecycle import (
    cancel_certificate,
    certificate_readiness,
    issue_certificate,
    use_certificate,
)
from pawkeeper.travel_reporting import (
    branch_travel_summary,
    destination_travel_summary,
    drafts_travelling_soon,
    expiring_certificates,
    vet_travel_summary,
)
from pawkeeper.travel_rules import get_travel_rule, list_travel_rules, set_travel_rule
from pawkeeper.vaccinations import record_vaccination
from pawkeeper.validation import format_instant, utc_today
from tests.conftest import (
    ACTOR,
    STAFF_ADD,
    assert_export_only,
    create_inactive_veterinarian,
    database_at_schema,
    err_cli_as,
    ok_cli_as,
    quality_findings,
    raw_sql,
    run_cli_as,
    seed_legacy_owner,
    table_names,
)

TODAY = utc_today()
TRAVEL = (TODAY + timedelta(days=5)).isoformat()
STAMP = format_instant(datetime.now(timezone.utc) - timedelta(hours=1))


def day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


def instant(offset_days: int) -> str:
    moment = datetime.now(timezone.utc) + timedelta(days=offset_days)
    return format_instant(moment)


def traveller(store: Store, clinic: dict[str, int], **overrides: Any) -> Any:
    defaults = {
        "owner_id": clinic["owner_id"],
        "name": "Pepper",
        "species": "dog",
        "microchip": "981020031234567",
    }
    return create_animal(store, actor=ACTOR, **{**defaults, **overrides})


def rabies(store: Store, clinic: dict[str, int], animal_id: int, **overrides: Any) -> Any:
    defaults = {
        "animal_id": animal_id,
        "vaccine": "rabies",
        "administered_on": day(-60),
        "interval_days": 365,
        "administered_by": clinic["veterinarian_id"],
    }
    return record_vaccination(store, actor=ACTOR, **{**defaults, **overrides})


def rule(store: Store, **overrides: Any) -> Any:
    defaults = {"country": "GB", "tapeworm_required": True, "tapeworm_window_hours": 120}
    return set_travel_rule(store, actor=ACTOR, **{**defaults, **overrides})


def draft(store: Store, animal_id: int, **overrides: Any) -> Any:
    defaults = {"animal_id": animal_id, "destination_country": "GB", "travel_on": TRAVEL}
    return create_certificate(store, actor=ACTOR, **{**defaults, **overrides})


def exam(store: Store, clinic: dict[str, int], certificate_id: int, **overrides: Any) -> Any:
    defaults = {
        "certificate_id": certificate_id,
        "veterinarian_id": clinic["veterinarian_id"],
        "at": STAMP,
    }
    return record_clinical_exam(store, actor=ACTOR, **{**defaults, **overrides})


def tapeworm(store: Store, clinic: dict[str, int], certificate_id: int, **overrides: Any) -> Any:
    defaults = {"certificate_id": certificate_id, "staff_id": clinic["nurse_id"], "at": STAMP}
    return record_tapeworm_treatment(store, actor=ACTOR, **{**defaults, **overrides})


def ready_draft(store: Store, clinic: dict[str, int]) -> Any:
    animal = traveller(store, clinic)
    rabies(store, clinic, animal["id"])
    rule(store)
    certificate = draft(store, animal["id"])
    exam(store, clinic, certificate["id"])
    return tapeworm(store, clinic, certificate["id"])


def issue(store: Store, clinic: dict[str, int], certificate_id: int, **overrides: Any) -> Any:
    defaults = {
        "certificate_id": certificate_id,
        "veterinarian_id": clinic["veterinarian_id"],
        "certificate_number": "GB-2026-001",
    }
    return issue_certificate(store, actor=ACTOR, **{**defaults, **overrides})


def test_rule_set_list_show_and_revise(store: Store) -> None:
    assert list_travel_rules(store) == []
    created = rule(store, country=" gb ", notes="tapeworm before entry")
    assert set(created) == set(TravelRule.__annotations__)
    assert created["country"] == "GB" and created["rabies_required"] is True
    assert created["rabies_min_days"] == 21 and created["exam_window_hours"] == 240
    assert created["tapeworm_required"] is True and created["tapeworm_window_hours"] == 120
    revised = rule(
        store,
        rabies_required=False,
        rabies_min_days=0,
        tapeworm_required=False,
        tapeworm_window_hours=None,
        exam_window_hours=72,
    )
    assert revised["id"] == created["id"] and revised["rabies_required"] is False
    assert revised["created_at"] == created["created_at"]
    assert get_travel_rule(store, country="gb")["exam_window_hours"] == 72
    assert [row["country"] for row in list_travel_rules(store)] == ["GB"]
    with pytest.raises(NotFoundError, match="no destination rule"):
        get_travel_rule(store, country="FR")


@pytest.mark.parametrize(
    "overrides",
    [
        {"rabies_min_days": 366},
        {"rabies_min_days": -1},
        {"exam_window_hours": 0},
        {"exam_window_hours": 2161},
        {"tapeworm_window_hours": 0},
        {"tapeworm_window_hours": 721},
        {"rabies_required": False},
        {"tapeworm_required": False},
        {"tapeworm_window_hours": None},
        {"country": " "},
    ],
)
def test_rule_validation(store: Store, overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        rule(store, **overrides)


def test_draft_snapshots_and_readiness_gaps(store: Store, clinic: dict[str, int]) -> None:
    animal = traveller(store, clinic)
    dose = rabies(store, clinic, animal["id"])
    certificate = draft(store, animal["id"], destination_country="gb", notes="ferry")
    assert set(certificate) == set(TravelCertificate.__annotations__)
    assert certificate["owner_id"] == clinic["owner_id"]
    assert certificate["owner_name"] == "Ada Lovelace"
    assert certificate["destination_country"] == "GB"
    assert certificate["microchip_number"] == "981020031234567"
    assert certificate["rabies_vaccination_id"] == dose["id"]
    assert certificate["rabies_administered_on"] == day(-60)
    assert certificate["rabies_due_on"] == day(305)
    assert certificate["status"] == "draft" and certificate["effective_status"] == "draft"
    assert certificate["days_to_travel"] == 5 and certificate["branch_code"] == "MAIN"
    gaps = certificate_readiness(store, certificate_id=certificate["id"])
    assert set(gaps) == set(CertificateReadiness.__annotations__)
    assert gaps["ready"] is False and gaps["unmet"] == ["destination_rule"]
    rule(store)
    after_rule = certificate_readiness(store, certificate_id=certificate["id"])
    assert after_rule["unmet"] == ["clinical_exam", "tapeworm"]
    with pytest.raises(InvalidStateError, match="unmet: clinical_exam, tapeworm"):
        issue(store, clinic, certificate["id"])


def test_draft_without_chip_or_rabies_names_both(store: Store, clinic: dict[str, int]) -> None:
    rule(store, tapeworm_required=False, tapeworm_window_hours=None)
    certificate = draft(store, clinic["animal_id"])
    assert certificate["microchip_number"] is None
    assert certificate["rabies_vaccination_id"] is None
    chip_gaps = certificate_readiness(store, certificate_id=certificate["id"])
    assert chip_gaps["unmet"] == ["microchip", "rabies", "clinical_exam"]
    details = {check["code"]: check["detail"] for check in chip_gaps["checks"]}
    assert "no microchip" in details["microchip"]
    assert "no rabies" in details["rabies"]
    # A chip recorded after the draft opened leaves the snapshot
    # empty until the draft is updated to take one.
    raw_sql(store, "UPDATE animals SET microchip = '555' WHERE id = ?", (clinic["animal_id"],))
    snapshot_gaps = certificate_readiness(store, certificate_id=certificate["id"])
    snapshot_detail = {c["code"]: c["detail"] for c in snapshot_gaps["checks"]}["microchip"]
    assert "no microchip snapshot" in snapshot_detail


def test_named_rabies_dose_must_be_this_animals_rabies(
    store: Store, clinic: dict[str, int]
) -> None:
    animal = traveller(store, clinic)
    other = traveller(store, clinic, name="Miso", species="cat", microchip="981020031234568")
    foreign = rabies(store, clinic, other["id"])
    distemper = rabies(store, clinic, animal["id"], vaccine="distemper")
    with pytest.raises(ValidationError, match="different animal"):
        draft(store, animal["id"], vaccination_id=foreign["id"])
    with pytest.raises(ValidationError, match="not a rabies"):
        draft(store, animal["id"], vaccination_id=distemper["id"])
    with pytest.raises(NotFoundError, match="vaccination 99"):
        draft(store, animal["id"], vaccination_id=99)
    dose = rabies(store, clinic, animal["id"], vaccine="Rabies booster")
    certificate = draft(store, animal["id"], vaccination_id=dose["id"])
    assert certificate["rabies_vaccination_id"] == dose["id"]


def test_update_refreshes_snapshots(store: Store, clinic: dict[str, int]) -> None:
    animal = traveller(store, clinic)
    certificate = draft(store, animal["id"])
    assert certificate["rabies_vaccination_id"] is None
    dose = rabies(store, clinic, animal["id"])
    updated = update_certificate(
        store,
        actor=ACTOR,
        certificate_id=certificate["id"],
        destination_country="fr",
        travel_on=day(9),
        notes="train",
    )
    assert updated["destination_country"] == "FR" and updated["travel_on"] == day(9)
    assert updated["rabies_vaccination_id"] == dose["id"] and updated["notes"] == "train"
    # A chip changed on the animal record makes the snapshot stale
    # until the draft is updated and re-snapshots it.
    raw_sql(store, "UPDATE animals SET microchip = '999' WHERE id = ?", (animal["id"],))
    stale_chip = certificate_readiness(store, certificate_id=certificate["id"])
    assert "microchip" in stale_chip["unmet"]
    refreshed = update_certificate(store, actor=ACTOR, certificate_id=certificate["id"])
    assert refreshed["microchip_number"] == "999" and refreshed["notes"] == "train"


def test_stamps_need_the_right_staff_and_a_draft(store: Store, clinic: dict[str, int]) -> None:
    animal = traveller(store, clinic)
    certificate = draft(store, animal["id"])
    with pytest.raises(ValidationError, match="not a veterinarian"):
        exam(store, clinic, certificate["id"], veterinarian_id=clinic["nurse_id"])
    former = create_inactive_veterinarian(store)
    with pytest.raises(InvalidStateError, match="inactive"):
        exam(store, clinic, certificate["id"], veterinarian_id=int(former["id"]))
    with pytest.raises(ValidationError, match="must not be in the future"):
        tapeworm(store, clinic, certificate["id"], at=instant(1))
    stamped = tapeworm(store, clinic, certificate["id"])
    assert stamped["tapeworm_treated_by_name"] == "Alan Turing"
    # Re-stamping a draft corrects it.
    restamped = tapeworm(
        store, clinic, certificate["id"], staff_id=clinic["veterinarian_id"], at=instant(-1)
    )
    assert restamped["tapeworm_treated_by_name"] == "Grace Hopper"


def test_rabies_wait_and_expiry_are_readiness_failures(
    store: Store, clinic: dict[str, int]
) -> None:
    rule(store, tapeworm_required=False, tapeworm_window_hours=None)
    recent = traveller(store, clinic)
    rabies(store, clinic, recent["id"], administered_on=day(-10))
    certificate = draft(store, recent["id"])
    exam(store, clinic, certificate["id"])
    wait_gaps = certificate_readiness(store, certificate_id=certificate["id"])
    assert wait_gaps["unmet"] == ["rabies"]
    assert "21-day wait" in wait_gaps["checks"][-2]["detail"]
    stale = traveller(store, clinic, name="Old", microchip="981020031234569")
    rabies(store, clinic, stale["id"], administered_on=day(-400), interval_days=365)
    expired = draft(store, stale["id"])
    exam(store, clinic, expired["id"])
    expiry_gaps = certificate_readiness(store, certificate_id=expired["id"])
    assert expiry_gaps["unmet"] == ["rabies"]
    assert "cover expired" in expiry_gaps["checks"][-2]["detail"]


def test_stamp_windows_are_measured_back_from_travel(store: Store, clinic: dict[str, int]) -> None:
    certificate = ready_draft(store, clinic)
    assert certificate_readiness(store, certificate_id=certificate["id"])["ready"] is True
    # An exam eleven days before a journey five days out is outside
    # the 240-hour window; re-stamping inside it restores readiness.
    exam(store, clinic, certificate["id"], at=instant(-6))
    exam_gaps = certificate_readiness(store, certificate_id=certificate["id"])
    assert exam_gaps["unmet"] == ["clinical_exam"]
    exam(store, clinic, certificate["id"])
    tapeworm(store, clinic, certificate["id"], at=instant(-1))
    tapeworm_gaps = certificate_readiness(store, certificate_id=certificate["id"])
    assert tapeworm_gaps["unmet"] == ["tapeworm"]
    # A stamp after the travel date is outside its window too.
    late = draft(store, clinic["animal_id"], travel_on=day(-1))
    exam(store, clinic, late["id"])
    late_gaps = certificate_readiness(store, certificate_id=late["id"], as_of=day(-2))
    exam_detail = {c["code"]: c["detail"] for c in late_gaps["checks"]}["clinical_exam"]
    assert "after the travel date" in exam_detail


def test_issue_use_and_immutability(store: Store, clinic: dict[str, int]) -> None:
    certificate = ready_draft(store, clinic)
    with pytest.raises(ValidationError, match="not a veterinarian"):
        issue(store, clinic, certificate["id"], veterinarian_id=clinic["nurse_id"])
    issued = issue(store, clinic, certificate["id"])
    assert issued["status"] == "issued" and issued["certificate_number"] == "GB-2026-001"
    assert issued["issuing_vet_name"] == "Grace Hopper" and issued["issued_at"] is not None
    issued_gaps = certificate_readiness(store, certificate_id=certificate["id"])
    assert issued_gaps["unmet"] == ["draft"]
    with pytest.raises(InvalidStateError, match="cannot become issued"):
        issue(store, clinic, certificate["id"], certificate_number="GB-2026-002")
    with pytest.raises(InvalidStateError, match="immutable"):
        update_certificate(store, actor=ACTOR, certificate_id=certificate["id"], notes="late")
    with pytest.raises(InvalidStateError, match="immutable"):
        exam(store, clinic, certificate["id"])
    with pytest.raises(ValidationError, match="before the certificate was issued"):
        use_certificate(store, actor=ACTOR, certificate_id=certificate["id"], at=instant(-2))
    used = use_certificate(store, actor=ACTOR, certificate_id=certificate["id"])
    assert used["status"] == "used" and used["used_at"] is not None
    with pytest.raises(InvalidStateError, match="final"):
        cancel_certificate(store, actor=ACTOR, certificate_id=certificate["id"], reason="no")


def test_certificate_number_is_unique(store: Store, clinic: dict[str, int]) -> None:
    first = ready_draft(store, clinic)
    issue(store, clinic, first["id"])
    animal = traveller(store, clinic, name="Second", microchip="981020031234570")
    rabies(store, clinic, animal["id"])
    second = draft(store, animal["id"])
    exam(store, clinic, second["id"])
    tapeworm(store, clinic, second["id"])
    with pytest.raises(ConflictError, match="already used"):
        issue(store, clinic, second["id"])


def test_cancel_draft_and_issued_with_reason(store: Store, clinic: dict[str, int]) -> None:
    animal = traveller(store, clinic, name="Drafty", microchip="981020031234571")
    certificate = draft(store, animal["id"])
    with pytest.raises(ValidationError, match="cancel reason"):
        cancel_certificate(store, actor=ACTOR, certificate_id=certificate["id"], reason=" ")
    cancelled = cancel_certificate(
        store, actor=ACTOR, certificate_id=certificate["id"], reason="trip postponed", at=STAMP
    )
    assert cancelled["status"] == "cancelled" and cancelled["cancel_reason"] == "trip postponed"
    ready = ready_draft(store, clinic)
    issued = issue(store, clinic, ready["id"])
    with pytest.raises(ValidationError, match="before the certificate was issued"):
        cancel_certificate(
            store,
            actor=ACTOR,
            certificate_id=issued["id"],
            reason="wrong chip",
            at=instant(-2),
        )
    cancelled = cancel_certificate(
        store, actor=ACTOR, certificate_id=issued["id"], reason="wrong chip"
    )
    assert cancelled["certificate_number"] == "GB-2026-001"


def test_expired_unused_and_use_after_travel(store: Store, clinic: dict[str, int]) -> None:
    animal = traveller(store, clinic)
    rabies(store, clinic, animal["id"], administered_on=day(-90))
    rule(store)
    certificate = draft(store, animal["id"], travel_on=day(-1))
    exam(store, clinic, certificate["id"], at=instant(-3))
    tapeworm(store, clinic, certificate["id"], at=instant(-2))
    readiness = certificate_readiness(store, certificate_id=certificate["id"], as_of=day(-2))
    assert readiness["ready"] is True
    issued = issue(store, clinic, certificate["id"], at=instant(-2))
    assert issued["effective_status"] == "expired" and issued["days_to_travel"] == -1
    assert [row["id"] for row in list_certificates(store, status="expired")] == [certificate["id"]]
    assert list_certificates(store, status="issued")[0]["effective_status"] == "expired"
    with pytest.raises(InvalidStateError, match="expired unused"):
        use_certificate(store, actor=ACTOR, certificate_id=certificate["id"])
    findings = quality_findings(
        store, "travel_certificate_expired_unused", as_of=f"{TODAY.isoformat()}T12:00:00Z"
    )
    assert [row["entity_id"] for row in findings] == [certificate["id"]]


def test_deceased_animal_cannot_travel(store: Store, clinic: dict[str, int]) -> None:
    animal = traveller(store, clinic)
    certificate = draft(store, animal["id"])
    record_death(
        store,
        actor=ACTOR,
        animal_id=animal["id"],
        manner="natural",
        died_at=STAMP,
        recorded_by=clinic["nurse_id"],
    )
    deceased_gaps = certificate_readiness(store, certificate_id=certificate["id"])
    assert "animal_living" in deceased_gaps["unmet"]
    with pytest.raises(InvalidStateError, match="deceased"):
        draft(store, animal["id"])
    with pytest.raises(InvalidStateError, match="deceased"):
        update_certificate(store, actor=ACTOR, certificate_id=certificate["id"], notes="x")
    with pytest.raises(InvalidStateError, match="deceased"):
        tapeworm(store, clinic, certificate["id"])


def test_list_filters_and_validation(store: Store, clinic: dict[str, int]) -> None:
    certificate = ready_draft(store, clinic)
    issue(store, clinic, certificate["id"])
    other = draft(store, clinic["animal_id"], destination_country="FR", travel_on=day(20))
    assert [row["id"] for row in list_certificates(store)] == [certificate["id"], other["id"]]
    assert [row["id"] for row in list_certificates(store, destination_country="fr")] == [
        other["id"]
    ]
    assert [row["id"] for row in list_certificates(store, owner_id=clinic["owner_id"])] == [
        certificate["id"],
        other["id"],
    ]
    assert list_certificates(store, animal_id=clinic["animal_id"])[0]["id"] == other["id"]
    assert list_certificates(store, branch="MAIN", status="draft")[0]["id"] == other["id"]
    assert get_certificate(store, certificate["id"])["status"] == "issued"
    with pytest.raises(ValidationError, match="status must be one of"):
        list_certificates(store, status="pending")
    with pytest.raises(NotFoundError, match="travel certificate 99"):
        get_certificate(store, 99)


def test_expiring_and_summaries_keep_zero_rows(store: Store, clinic: dict[str, int]) -> None:
    create_branch(store, actor=ACTOR, code="NORTH", name="Northgate")
    rule(store, country="FR", tapeworm_required=False, tapeworm_window_hours=None)
    certificate = ready_draft(store, clinic)
    issue(store, clinic, certificate["id"])
    draft(store, clinic["animal_id"], destination_country="ES", travel_on=day(3))
    expiring = expiring_certificates(store, within_days=7)
    assert [row["id"] for row in expiring] == [certificate["id"]]
    assert expiring_certificates(store, within_days=4) == []
    soon = drafts_travelling_soon(store)
    assert [row["destination_country"] for row in soon] == ["ES"]
    assert drafts_travelling_soon(store, within_days=2) == []
    assert drafts_travelling_soon(store, branch="NORTH") == []
    assert expiring_certificates(store, branch="NORTH") == []
    with pytest.raises(ValidationError, match="within days"):
        expiring_certificates(store, within_days=367)
    branches = branch_travel_summary(store)
    assert set(branches[0]) == set(BranchTravelSummary.__annotations__)
    by_code = {row["branch_code"]: row for row in branches}
    assert by_code["MAIN"]["certificates"] == 2 and by_code["MAIN"]["issued"] == 1
    assert by_code["MAIN"]["draft"] == 1 and by_code["MAIN"]["upcoming_issued"] == 1
    assert by_code["MAIN"]["next_travel_on"] == TRAVEL and by_code["MAIN"]["expired"] == 0
    assert by_code["NORTH"]["certificates"] == 0 and by_code["NORTH"]["next_travel_on"] is None
    destinations = destination_travel_summary(store)
    assert set(destinations[0]) == set(DestinationTravelSummary.__annotations__)
    by_country = {row["destination_country"]: row for row in destinations}
    assert by_country["GB"]["issued"] == 1 and by_country["GB"]["has_rule"] is True
    assert by_country["FR"]["certificates"] == 0 and by_country["FR"]["has_rule"] is True
    assert by_country["ES"]["draft"] == 1 and by_country["ES"]["has_rule"] is False
    scoped = destination_travel_summary(store, branch="NORTH")
    assert all(row["certificates"] == 0 for row in scoped)
    vets = vet_travel_summary(store)
    assert set(vets[0]) == set(VetTravelSummary.__annotations__)
    assert [(row["staff_name"], row["certificates"], row["issued"]) for row in vets] == [
        ("Grace Hopper", 1, 1)
    ]
    assert vets[0]["upcoming_issued"] == 1 and vets[0]["next_travel_on"] == TRAVEL
    assert vet_travel_summary(store, as_of=day(10))[0]["expired"] == 1
    later = branch_travel_summary(store, as_of=day(10))
    assert {row["branch_code"]: row for row in later}["MAIN"]["expired"] == 1


def test_draft_travelling_soon_quality_check(store: Store, clinic: dict[str, int]) -> None:
    soon = draft(store, clinic["animal_id"], travel_on=day(3))
    draft(store, clinic["animal_id"], travel_on=day(30))
    findings = quality_findings(
        store, "travel_certificate_draft_unissued_soon", as_of=f"{TODAY.isoformat()}T12:00:00Z"
    )
    assert [row["entity_id"] for row in findings] == [soon["id"]]
    assert "still a draft" in str(findings[0]["detail"])


def test_export_health_and_migration_44(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    certificate = ready_draft(store, clinic)
    issue(store, clinic, certificate["id"])
    assert store.schema_version == 46
    health = health_report(store)
    assert health["status"] == "ok"
    assert health["counts"]["certificate_requirements"] == 1
    assert health["counts"]["travel_certificates"] == 1
    assert_export_only(store, tmp_path, ("certificate_requirements", "travel_certificates"))
    path = tmp_path / "old.db"
    seed_legacy_owner(database_at_schema(path, 43))
    with Store(path) as upgraded:
        assert upgraded.schema_version == 46
        assert {"certificate_requirements", "travel_certificates"} <= table_names(upgraded)
        # CHECKs mirror the domain rules even for raw writes.
        with pytest.raises(Exception, match="CHECK"):
            raw_sql(
                upgraded,
                "INSERT INTO certificate_requirements (country, rabies_required,"
                " rabies_min_days, tapeworm_required, tapeworm_window_hours,"
                " exam_window_hours, created_by, created_at, updated_by, updated_at)"
                " VALUES ('GB', 1, 21, 1, NULL, 240, 'x', 't', 'x', 't')",
            )
        with pytest.raises(Exception, match="CHECK"):
            raw_sql(
                upgraded,
                "INSERT INTO travel_certificates (animal_id, owner_id, branch_id,"
                " destination_country, travel_on, status, created_by, created_at)"
                " VALUES (1, 1, 1, 'GB', '2027-01-01', 'issued', 'x', 't')",
            )


def test_travel_cli_flow_and_strict_issue(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "clinic.db"
    ok_cli_as(db, ACTOR, "init")
    ok_cli_as(db, ACTOR, "owner", "add", "--name", "Ada", "--email", "ada@example.com")
    animal = ("animal", "add", "--owner-id", "1", "--name", "Pepper", "--species", "dog")
    ok_cli_as(db, ACTOR, *animal, "--microchip", "981020031234567")
    ok_cli_as(db, ACTOR, *STAFF_ADD)
    dose = ("vaccination", "record", "--animal-id", "1", "--vaccine", "rabies")
    ok_cli_as(
        db,
        ACTOR,
        *dose,
        "--administered-on",
        day(-60),
        "--interval-days",
        "365",
        "--administered-by",
        "1",
    )
    rule_argv = ("travel-rule", "set", "--country", "GB", "--tapeworm")
    ok_cli_as(db, "manager", *rule_argv, "--tapeworm-window-hours", "120")
    ok_cli_as(db, ACTOR, "travel-rule", "list")
    ok_cli_as(db, ACTOR, "travel-rule", "show", "--country", "GB")
    draft_argv = ("travel-certificate", "add", "--animal-id", "1", "--destination", "GB")
    ok_cli_as(db, ACTOR, *draft_argv, "--travel-on", TRAVEL)
    # Unmet requirements are a negative answer, exit 1.
    assert run_cli_as(db, ACTOR, "travel-certificate", "readiness", "1") == 1
    capsys.readouterr()
    exam_argv = ("travel-certificate", "record-exam", "1", "--veterinarian-id", "1")
    ok_cli_as(db, ACTOR, *exam_argv, "--at", STAMP)
    tape_argv = ("travel-certificate", "record-tapeworm", "1", "--staff-id", "1")
    ok_cli_as(db, ACTOR, *tape_argv, "--at", STAMP)
    ok_cli_as(db, ACTOR, "travel-certificate", "readiness", "1")
    # Strict mode: only a veterinarian actor may issue.
    for name, role in (("root", "admin"), ("reception", "receptionist"), ("grace", "veterinarian")):
        ok_cli_as(db, "root", "actor", "add", "--name", name, "--role", role)
    ok_cli_as(db, "root", "settings", "strict-actor", "--on")
    issue_argv = (
        "travel-certificate",
        "issue",
        "1",
        "--veterinarian-id",
        "1",
        "--certificate-number",
        "GB-1",
    )
    code, err = err_cli_as(db, "reception", capsys, *issue_argv)
    assert code == 1 and "permission_denied" in err
    ok_cli_as(db, "grace", *issue_argv)
    for verb in ("show", "branch-summary", "destination-summary", "vet-summary"):
        ok_cli_as(db, ACTOR, "travel-certificate", verb, *(("1",) if verb == "show" else ()))
    ok_cli_as(db, ACTOR, "travel-certificate", "list", "--status", "issued")
    ok_cli_as(db, ACTOR, "travel-certificate", "expiring", "--within-days", "7")
    ok_cli_as(db, ACTOR, "travel-certificate", "drafts-soon")
    ok_cli_as(db, "reception", "travel-certificate", "use", "1")
    code, err = err_cli_as(db, ACTOR, capsys, "travel-certificate", "show", "99")
    assert code == 1 and "not_found" in err
    bad_rule = ("travel-rule", "set", "--country", "FR", "--exam-window-hours", "0")
    code, err = err_cli_as(db, "root", capsys, *bad_rule)
    assert code == 2 and "validation_error" in err
