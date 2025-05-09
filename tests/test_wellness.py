"""Preventive wellness: protocols, enrolments, checks, parasite cover."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    ACTOR,
    assert_export_only,
    create_inactive_veterinarian,
    database_at_schema,
    err_cli_as,
    ok_cli_as,
    ok_json_as,
    seed_cli_clinic,
    seed_legacy_owner,
    table_names,
)
from vetora.branches import create_branch
from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from vetora.health import health_report
from vetora.registry import create_animal, create_staff
from vetora.results_wellness import (
    ComplianceRow,
    OverdueEnrolment,
    ParasiteDue,
    ParasiteTreatment,
    ProtocolDetail,
    ProtocolItem,
    ScreeningProtocol,
    WellnessCheck,
    WellnessCheckDetail,
    WellnessCheckItem,
    WellnessEnrolment,
)
from vetora.store import Store
from vetora.transfer import export_entity
from vetora.transfer_import import import_entity
from vetora.wellness import (
    add_protocol_item,
    create_protocol,
    get_protocol,
    life_stage_for,
    list_protocol_items,
    list_protocols,
    protocol_detail,
    set_protocol_active,
)
from vetora.wellness_checks import check_detail, list_checks, record_check
from vetora.wellness_enrolments import (
    change_enrolment_status,
    enrol_animal,
    get_enrolment,
    list_enrolments,
    overdue_enrolments,
)
from vetora.wellness_parasite import list_treatments, record_treatment, treatments_due
from vetora.wellness_reporting import compliance_report


def make_protocol(store: Store, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "code": "DOG-ADULT",
        "name": "Adult dog screen",
        "species": "dog",
        "life_stage": "adult",
        "interval_days": 365,
        **overrides,
    }
    return dict(create_protocol(store, **values))


def add_item(store: Store, protocol_id: int, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "protocol_id": protocol_id,
        "kind": "exam",
        "label": "Full exam",
        **overrides,
    }
    return dict(add_protocol_item(store, **values))


def make_animal(
    store: Store, clinic: dict[str, int], *, name: str = "Rex", **overrides: Any
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "owner_id": clinic["owner_id"],
        "name": name,
        "species": "dog",
        "birth_date": "2022-01-01",
        **overrides,
    }
    return dict(create_animal(store, **values))


def enrol(
    store: Store, clinic: dict[str, int], animal_id: int, protocol_id: int, **kw: Any
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": animal_id,
        "protocol_id": protocol_id,
        "enrolled_by": clinic["veterinarian_id"],
        "enrolled_on": "2026-01-01",
        **kw,
    }
    return dict(enrol_animal(store, **values))


def screened(store: Store, clinic: dict[str, int]) -> tuple[int, int, int, int]:
    """Protocol with required exam + optional blood, animal enrolled."""
    protocol = make_protocol(store)
    exam = add_item(store, protocol["id"])
    blood = add_item(store, protocol["id"], kind="blood", label="Blood panel", required=False)
    animal = make_animal(store, clinic)
    enrolment = enrol(store, clinic, animal["id"], protocol["id"])
    return protocol["id"], exam["id"], blood["id"], enrolment["id"]


def check(
    store: Store, clinic: dict[str, int], enrolment_id: int, items: list[dict], **kw: Any
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "enrolment_id": enrolment_id,
        "checked_by": clinic["veterinarian_id"],
        "overall_status": "pass",
        "items": items,
        "checked_on": "2026-01-01",
        **kw,
    }
    return dict(record_check(store, **values))


@pytest.mark.parametrize(
    ("species", "age_days", "stage"),
    [
        ("dog", 0, "puppy"),
        ("dog", 364, "puppy"),
        ("dog", 365, "adult"),
        ("dog", 2554, "adult"),
        ("dog", 2555, "senior"),
        ("cat", 364, "kitten"),
        ("cat", 365, "adult"),
        ("cat", 3649, "adult"),
        ("cat", 3650, "senior"),
        ("rabbit", 100, "juvenile"),
        ("rabbit", 365, "adult"),
        ("rabbit", 2555, "senior"),
    ],
)
def test_life_stage_boundaries(species: str, age_days: int, stage: str) -> None:
    born = date(2020, 1, 1)
    assert life_stage_for(species, born.isoformat(), born + timedelta(days=age_days)) == stage


def test_life_stage_unknown_birth_and_before_birth() -> None:
    assert life_stage_for("dog", None, date(2026, 1, 1)) is None
    with pytest.raises(ValidationError, match="before the animal's birth"):
        life_stage_for("dog", "2026-01-02", date(2026, 1, 1))


def test_protocol_validation_and_lifecycle(store: Store, clinic: dict[str, int]) -> None:
    with pytest.raises(ValidationError, match="puppy protocol is for dogs"):
        make_protocol(store, code="PUP", species="cat", life_stage="puppy")
    with pytest.raises(ValidationError, match="kitten protocol is for cats"):
        make_protocol(store, code="KIT", species="dog", life_stage="kitten")
    with pytest.raises(ValidationError, match="protocol code must be"):
        make_protocol(store, code="bad code!")
    with pytest.raises(ValidationError, match="interval days must be between"):
        make_protocol(store, interval_days=0)
    protocol = make_protocol(store, code="dog-adult")
    assert protocol["code"] == "DOG-ADULT" and protocol["active"] is True
    with pytest.raises(ConflictError, match="already exists"):
        make_protocol(store)
    exam = add_item(store, protocol["id"])
    assert exam["required"] is True
    with pytest.raises(ConflictError, match="already has a exam item"):
        add_item(store, protocol["id"])
    add_item(store, protocol["id"], kind="dental", label="Teeth", required=False)
    detail = protocol_detail(store, protocol_id=protocol["id"])
    assert [item["label"] for item in detail["items"]] == ["Full exam", "Teeth"]
    assert list_protocols(store, species="DOG", life_stage="adult")[0]["id"] == protocol["id"]
    assert list_protocols(store, species="cat") == []
    inactive = set_protocol_active(store, actor=ACTOR, protocol_id=protocol["id"], active=False)
    assert inactive["active"] is False
    assert list_protocols(store, active_only=True) == []
    with pytest.raises(InvalidStateError, match="already inactive"):
        set_protocol_active(store, actor=ACTOR, protocol_id=protocol["id"], active=False)
    assert (
        set_protocol_active(store, actor=ACTOR, protocol_id=protocol["id"], active=True)["active"]
        is True
    )
    with pytest.raises(InvalidStateError, match="already active"):
        set_protocol_active(store, actor=ACTOR, protocol_id=protocol["id"], active=True)
    with pytest.raises(NotFoundError, match="does not exist"):
        get_protocol(store, 999)
    with pytest.raises(NotFoundError, match="does not exist"):
        list_protocol_items(store, protocol_id=999)


def test_enrolment_matching_rules(store: Store, clinic: dict[str, int]) -> None:
    protocol = make_protocol(store)
    cat = make_animal(store, clinic, name="Miso", species="cat")
    with pytest.raises(ValidationError, match="is for dog, not cat"):
        enrol(store, clinic, cat["id"], protocol["id"])
    puppy = make_animal(store, clinic, name="Pip", birth_date="2025-06-01")
    with pytest.raises(ValidationError, match="this animal is puppy"):
        enrol(store, clinic, puppy["id"], protocol["id"])
    unknown = make_animal(store, clinic, name="Stray", birth_date=None)
    with pytest.raises(ValidationError, match="birth date is unknown"):
        enrol(store, clinic, unknown["id"], protocol["id"])
    any_stage = make_protocol(store, code="DOG-ANY", life_stage="any", interval_days=180)
    enrolled = enrol(store, clinic, unknown["id"], any_stage["id"])
    assert enrolled["next_due_on"] == "2026-01-01"  # first check due at enrolment
    assert enrolled["branch_code"] == "MAIN"
    with pytest.raises(ConflictError, match="already has an open enrolment"):
        enrol(store, clinic, unknown["id"], any_stage["id"])
    change_enrolment_status(store, actor=ACTOR, enrolment_id=enrolled["id"], new_status="paused")
    with pytest.raises(ConflictError, match="already has an open enrolment"):
        enrol(store, clinic, unknown["id"], any_stage["id"])
    change_enrolment_status(store, actor=ACTOR, enrolment_id=enrolled["id"], new_status="cancelled")
    again = enrol(store, clinic, unknown["id"], any_stage["id"], enrolled_on="2026-02-01")
    assert again["id"] != enrolled["id"]
    set_protocol_active(store, actor=ACTOR, protocol_id=protocol["id"], active=False)
    adult = make_animal(store, clinic, name="Rex")
    with pytest.raises(InvalidStateError, match="is inactive"):
        enrol(store, clinic, adult["id"], protocol["id"])
    with pytest.raises(ValidationError, match="next due on must not be before"):
        enrol(
            store,
            clinic,
            adult["id"],
            any_stage["id"],
            next_due_on="2025-12-31",
        )
    inactive_vet = create_inactive_veterinarian(store)
    with pytest.raises(InvalidStateError, match="is inactive"):
        enrol(
            store,
            clinic,
            adult["id"],
            any_stage["id"],
            enrolled_by=inactive_vet["id"],
        )
    with pytest.raises(ValidationError, match="must not be in the future"):
        enrol(store, clinic, adult["id"], any_stage["id"], enrolled_on="2999-01-01")


def test_enrolment_transitions_and_overdue(store: Store, clinic: dict[str, int]) -> None:
    _, _, _, enrolment_id = screened(store, clinic)
    overdue = overdue_enrolments(store, as_of="2026-01-11")
    assert [(row["id"], row["days_overdue"]) for row in overdue] == [(enrolment_id, 10)]
    assert overdue_enrolments(store, as_of="2025-12-31") == []
    paused = change_enrolment_status(
        store, actor=ACTOR, enrolment_id=enrolment_id, new_status="paused"
    )
    assert paused["status"] == "paused"
    assert overdue_enrolments(store, as_of="2026-01-11") == []
    resumed = change_enrolment_status(
        store, actor=ACTOR, enrolment_id=enrolment_id, new_status="active"
    )
    assert resumed["next_due_on"] == "2026-01-01"  # pausing never moves the due date
    with pytest.raises(InvalidStateError, match="cannot become active"):
        change_enrolment_status(store, actor=ACTOR, enrolment_id=enrolment_id, new_status="active")
    change_enrolment_status(store, actor=ACTOR, enrolment_id=enrolment_id, new_status="completed")
    with pytest.raises(InvalidStateError, match="it is final"):
        change_enrolment_status(store, actor=ACTOR, enrolment_id=enrolment_id, new_status="active")
    assert list_enrolments(store, status="completed")[0]["id"] == enrolment_id
    assert get_enrolment(store, enrolment_id)["status"] == "completed"


def test_check_coverage_and_findings(store: Store, clinic: dict[str, int]) -> None:
    _, exam, blood, enrolment_id = screened(store, clinic)
    with pytest.raises(ValidationError, match="required checklist items not recorded"):
        check(store, clinic, enrolment_id, [{"protocol_item_id": blood, "status": "done"}])
    with pytest.raises(ValidationError, match="skipped without a reason"):
        check(store, clinic, enrolment_id, [{"protocol_item_id": exam, "status": "skipped"}])
    with pytest.raises(ValidationError, match="needs a finding"):
        check(
            store,
            clinic,
            enrolment_id,
            [{"protocol_item_id": exam, "status": "abnormal"}],
            overall_status="follow_up",
        )
    with pytest.raises(ValidationError, match="cannot pass overall"):
        check(
            store,
            clinic,
            enrolment_id,
            [{"protocol_item_id": exam, "status": "abnormal", "finding": "murmur"}],
        )
    with pytest.raises(ValidationError, match="recorded twice"):
        check(
            store,
            clinic,
            enrolment_id,
            [
                {"protocol_item_id": exam, "status": "done"},
                {"protocol_item_id": exam, "status": "done"},
            ],
        )
    with pytest.raises(ValidationError, match="not on this protocol"):
        check(store, clinic, enrolment_id, [{"protocol_item_id": 999, "status": "done"}])
    with pytest.raises(ValidationError, match="item status must be one of"):
        check(store, clinic, enrolment_id, [{"protocol_item_id": exam, "status": "fine"}])
    # Optional item omitted; required skipped with a reason is honest cover.
    result = check(
        store,
        clinic,
        enrolment_id,
        [{"protocol_item_id": exam, "status": "skipped", "finding": "too stressed"}],
        overall_status="follow_up",
    )
    assert result["check"]["next_due_on"] == "2027-01-01"
    assert get_enrolment(store, enrolment_id)["next_due_on"] == "2027-01-01"
    abnormal = check(
        store,
        clinic,
        enrolment_id,
        [
            {"protocol_item_id": exam, "status": "abnormal", "finding": "murmur"},
            {"protocol_item_id": blood, "status": "done", "finding": "normal panel"},
        ],
        overall_status="refer",
        checked_on="2026-06-01",
        notes="cardiology",
    )
    assert abnormal["check"]["next_due_on"] == "2027-06-01"
    assert [item["status"] for item in abnormal["items"]] == ["abnormal", "done"]
    listed = list_checks(store, enrolment_id=enrolment_id)
    assert [row["overall_status"] for row in listed] == ["refer", "follow_up"]
    assert check_detail(store, check_id=listed[0]["id"])["items"][0]["finding"] == "murmur"


def test_check_guards(store: Store, clinic: dict[str, int]) -> None:
    _, exam, _, enrolment_id = screened(store, clinic)
    items = [{"protocol_item_id": exam, "status": "done"}]
    with pytest.raises(ValidationError, match="not a veterinarian"):
        check(store, clinic, enrolment_id, items, checked_by=clinic["nurse_id"])
    inactive_vet = create_inactive_veterinarian(store)
    with pytest.raises(InvalidStateError, match="is inactive"):
        check(store, clinic, enrolment_id, items, checked_by=inactive_vet["id"])
    with pytest.raises(ValidationError, match="before the enrolment"):
        check(store, clinic, enrolment_id, items, checked_on="2025-12-31")
    change_enrolment_status(store, actor=ACTOR, enrolment_id=enrolment_id, new_status="paused")
    with pytest.raises(InvalidStateError, match="only an active enrolment"):
        check(store, clinic, enrolment_id, items)
    with pytest.raises(NotFoundError, match="does not exist"):
        check_detail(store, check_id=999)


def test_parasite_defaults_override_duplicate_and_due(store: Store, clinic: dict[str, int]) -> None:
    animal = make_animal(store, clinic)
    flea = record_treatment(
        store,
        actor=ACTOR,
        animal_id=animal["id"],
        product="SpotOn",
        kind="flea",
        administered_by=clinic["nurse_id"],
        administered_on="2026-01-01",
    )
    assert flea["next_due_on"] == "2026-01-31"
    worm = record_treatment(
        store,
        actor=ACTOR,
        animal_id=animal["id"],
        product="Wormer",
        kind="worm",
        administered_by=clinic["nurse_id"],
        administered_on="2026-01-01",
        batch="B7",
    )
    assert worm["next_due_on"] == "2026-04-01" and worm["batch"] == "B7"
    with pytest.raises(ConflictError, match="flea cover was already recorded"):
        record_treatment(
            store,
            actor=ACTOR,
            animal_id=animal["id"],
            product="Other",
            kind="flea",
            administered_by=clinic["nurse_id"],
            administered_on="2026-01-01",
        )
    combined = record_treatment(
        store,
        actor=ACTOR,
        animal_id=animal["id"],
        product="AllInOne",
        kind="combined",
        administered_by=clinic["nurse_id"],
        administered_on="2026-01-15",
        interval_days=84,
    )
    assert combined["next_due_on"] == "2026-04-09"
    # Renewing flea cover early supersedes the old due date.
    record_treatment(
        store,
        actor=ACTOR,
        animal_id=animal["id"],
        product="SpotOn",
        kind="flea",
        administered_by=clinic["nurse_id"],
        administered_on="2026-01-20",
    )
    due = treatments_due(store, as_of="2026-02-10")
    assert due == []  # latest flea cover runs to 2026-02-19
    due = treatments_due(store, as_of="2026-04-02")
    assert [(row["kind"], row["days_overdue"]) for row in due] == [
        ("flea", 42),
        ("worm", 1),
    ]
    assert [row["kind"] for row in list_treatments(store, animal_id=animal["id"])] == [
        "flea",
        "combined",
        "worm",
        "flea",
    ]
    assert len(list_treatments(store, animal_id=animal["id"], kind="flea")) == 2
    with pytest.raises(ValidationError, match="must not be in the future"):
        record_treatment(
            store,
            actor=ACTOR,
            animal_id=animal["id"],
            product="SpotOn",
            kind="tick",
            administered_by=clinic["nurse_id"],
            administered_on="2999-01-01",
        )


def test_compliance_per_branch_and_species(store: Store, clinic: dict[str, int]) -> None:
    protocol = make_protocol(store, code="ANY-ANY", species="any", life_stage="any")
    dog_a = make_animal(store, clinic, name="A")
    dog_b = make_animal(store, clinic, name="B")
    cat = make_animal(store, clinic, name="C", species="cat")
    enrol(store, clinic, dog_a["id"], protocol["id"], next_due_on="2026-06-01")
    enrol(store, clinic, dog_b["id"], protocol["id"])  # due 2026-01-01
    enrol(store, clinic, cat["id"], protocol["id"], next_due_on="2026-06-01")
    north = create_branch(store, actor=ACTOR, code="NORTH", name="North")
    north_nurse = create_staff(
        store,
        actor=ACTOR,
        full_name="Nina North",
        role="nurse",
        email="nina@example.com",
        branch=north["id"],
    )
    dog_c = make_animal(store, clinic, name="D")
    paused = enrol(store, clinic, dog_c["id"], protocol["id"], enrolled_by=north_nurse["id"])
    change_enrolment_status(store, actor=ACTOR, enrolment_id=paused["id"], new_status="paused")
    rows = compliance_report(store, as_of="2026-02-01")
    assert [
        (row["branch_code"], row["species"], row["enrolments"], row["compliance_percent"])
        for row in rows
    ] == [("MAIN", "dog", 2, 50.0), ("MAIN", "cat", 1, 100.0)]
    assert rows[0]["up_to_date"] == 1 and rows[0]["overdue"] == 1
    assert compliance_report(store, as_of="2026-02-01", species="cat") == [rows[1]]
    assert compliance_report(store, as_of="2026-02-01", branch="NORTH") == []
    # Due on the as-of day itself is claimed by the overdue list, not compliant.
    on_day = compliance_report(store, as_of="2026-01-01", species="dog")
    assert on_day[0]["compliance_percent"] == 50.0


def test_result_shapes_health_and_transfer(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    protocol_id, exam, _, enrolment_id = screened(store, clinic)
    result = check(store, clinic, enrolment_id, [{"protocol_item_id": exam, "status": "done"}])
    animal_id = get_enrolment(store, enrolment_id)["animal_id"]
    treatment = record_treatment(
        store,
        actor=ACTOR,
        animal_id=animal_id,
        product="SpotOn",
        kind="flea",
        administered_by=clinic["nurse_id"],
        administered_on="2026-01-01",
    )
    detail = protocol_detail(store, protocol_id=protocol_id)
    assert set(detail) == set(ProtocolDetail.__annotations__)
    assert set(detail["protocol"]) == set(ScreeningProtocol.__annotations__)
    assert set(detail["items"][0]) == set(ProtocolItem.__annotations__)
    assert set(get_enrolment(store, enrolment_id)) == set(WellnessEnrolment.__annotations__)
    overdue = overdue_enrolments(store, as_of="2027-01-02")
    assert set(overdue[0]) == set(OverdueEnrolment.__annotations__)
    assert set(result) == set(WellnessCheckDetail.__annotations__)
    assert set(result["check"]) == set(WellnessCheck.__annotations__)
    assert set(result["items"][0]) == set(WellnessCheckItem.__annotations__)
    assert set(treatment) == set(ParasiteTreatment.__annotations__)
    due = treatments_due(store, as_of="2026-02-01")
    assert set(due[0]) == set(ParasiteDue.__annotations__)
    compliance = compliance_report(store, as_of="2026-02-01")
    assert set(compliance[0]) == set(ComplianceRow.__annotations__)
    counts = health_report(store)["counts"]
    assert counts["screening_protocols"] == 1
    assert counts["protocol_items"] == 2
    assert counts["wellness_enrolments"] == 1
    assert counts["wellness_checks"] == 1
    assert counts["wellness_check_items"] == 1
    assert counts["parasite_treatments"] == 1
    assert_export_only(
        store,
        tmp_path,
        ("wellness_enrolments", "wellness_checks", "parasite_treatments"),
    )
    # Protocols and items are reference data: they import into a fresh store.
    for entity in ("screening_protocols", "protocol_items"):
        export_entity(
            store, entity=entity, export_format="json", out_path=str(tmp_path / f"{entity}.json")
        )
    with Store(tmp_path / "fresh.db") as fresh:
        for entity in ("screening_protocols", "protocol_items"):
            imported = import_entity(
                fresh,
                actor=ACTOR,
                entity=entity,
                import_format="json",
                in_path=str(tmp_path / f"{entity}.json"),
            )
            assert imported["imported"] == (1 if entity == "screening_protocols" else 2)
        assert protocol_detail(fresh, protocol_id=1)["items"][0]["label"] == "Full exam"
    audit = store.connection.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity IN"
        " ('screening_protocol', 'wellness_enrolment', 'wellness_check',"
        " 'parasite_treatment')"
    ).fetchone()[0]
    assert audit == 4


def test_cli_wellness_json_and_exit_codes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "clinic.db"
    seed_cli_clinic(db)
    ok_cli_as(
        db,
        ACTOR,
        "screening-protocol",
        "add",
        "--code",
        "DOG-ANY",
        "--name",
        "Dog screen",
        "--species",
        "dog",
        "--life-stage",
        "any",
        "--interval-days",
        "365",
    )
    ok_cli_as(
        db,
        ACTOR,
        "screening-protocol",
        "item-add",
        "--protocol-id",
        "1",
        "--kind",
        "exam",
        "--label",
        "Full exam",
    )
    ok_cli_as(
        db,
        ACTOR,
        "wellness-enrolment",
        "add",
        "--animal-id",
        "1",
        "--protocol-id",
        "1",
        "--enrolled-by",
        "1",
        "--enrolled-on",
        "2026-01-01",
    )
    payload = ok_json_as(
        db,
        ACTOR,
        capsys,
        "wellness-check",
        "record",
        "--enrolment-id",
        "1",
        "--checked-by",
        "1",
        "--overall-status",
        "pass",
        "--checked-on",
        "2026-01-01",
        "--item",
        "1:done:bright",
    )
    assert isinstance(payload, dict)
    assert payload["check"]["next_due_on"] == "2027-01-01"
    assert payload["items"][0]["finding"] == "bright"
    code, err = err_cli_as(
        db,
        ACTOR,
        capsys,
        "wellness-check",
        "record",
        "--enrolment-id",
        "1",
        "--checked-by",
        "1",
        "--overall-status",
        "pass",
        "--item",
        "nonsense",
    )
    assert code == 2 and "ID:STATUS" in err
    code, err = err_cli_as(
        db,
        ACTOR,
        capsys,
        "parasite-treatment",
        "record",
        "--animal-id",
        "99",
        "--product",
        "SpotOn",
        "--kind",
        "flea",
        "--administered-by",
        "1",
    )
    assert code == 1 and "does not exist" in err
    compliance = ok_json_as(
        db, ACTOR, capsys, "wellness-enrolment", "compliance", "--as-of", "2026-06-01"
    )
    assert compliance == [
        {
            "branch_code": "MAIN",
            "compliance_percent": 100.0,
            "enrolments": 1,
            "overdue": 0,
            "species": "dog",
            "up_to_date": 1,
        }
    ]
    assert json.loads(json.dumps(compliance)) == compliance


def test_migration_29_upgrades_a_schema_28_database(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    connection = database_at_schema(path, 28)
    seed_legacy_owner(connection)
    with Store(path) as upgraded:
        assert upgraded.schema_version == 29
        assert {
            "screening_protocols",
            "protocol_items",
            "wellness_enrolments",
            "wellness_checks",
            "wellness_check_items",
            "parasite_treatments",
        } <= table_names(upgraded)
        owner = upgraded.connection.execute("SELECT full_name FROM owners WHERE id = 1").fetchone()
        assert owner[0] == "Ada"
        assert health_report(upgraded)["counts"]["wellness_enrolments"] == 0
