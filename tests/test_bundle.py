"""Animal bundle export/import: round-trip, refusal, partial import."""

from __future__ import annotations

import copy
import json
import re
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from pawkeeper.billing import add_invoice_line, create_invoice, issue_invoice
from pawkeeper.branches import create_branch
from pawkeeper.bundle_export import bundle_text, export_bundle
from pawkeeper.bundle_files import export_bundle_file, import_bundle_file, validate_bundle_file
from pawkeeper.bundle_import import import_bundle
from pawkeeper.bundle_profile import validate_bundle
from pawkeeper.clinical import (
    add_diagnosis,
    add_treatment,
    close_visit,
    open_visit,
    set_treatment_status,
)
from pawkeeper.errors import ValidationError
from pawkeeper.lab import add_lab_result, collect_lab_sample, order_lab_test
from pawkeeper.registry import create_animal, create_owner, create_staff
from pawkeeper.store import Store
from pawkeeper.vaccinations import record_vaccination
from tests.conftest import ACTOR, run_cli_as


def seed_record(store: Store, clinic: dict[str, int]) -> int:
    opened = open_visit(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=clinic["veterinarian_id"],
        started_at="2026-01-05T10:05:00Z",
        presenting_complaint="limp | left hind",
        weight_grams=8100,
    )
    visit_id = int(opened["id"])
    add_diagnosis(store, actor=ACTOR, visit_id=visit_id, code="M25", description="joint pain")
    treatment = add_treatment(
        store,
        actor=ACTOR,
        visit_id=visit_id,
        kind="medication",
        description="meloxicam 1mg daily",
    )
    set_treatment_status(
        store,
        actor=ACTOR,
        treatment_id=treatment["id"],
        status="done",
        performed_by=clinic["veterinarian_id"],
        performed_at="2026-01-05T10:30:00Z",
    )
    vaccination = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "vaccine": "rabies",
        "administered_on": "2026-01-05",
        "interval_days": 365,
        "administered_by": clinic["veterinarian_id"],
        "batch": "L1",
        "visit_id": visit_id,
    }
    record_vaccination(store, **vaccination)  # type: ignore[arg-type]
    lab = order_lab_test(
        store,
        actor=ACTOR,
        test_name="CBC",
        sample_type="blood",
        ordered_by=clinic["veterinarian_id"],
        animal_id=clinic["animal_id"],
        visit_id=visit_id,
        ordered_at="2026-01-05T10:15:00Z",
    )
    collect_lab_sample(store, actor=ACTOR, order_id=lab["id"], collected_at="2026-01-05T10:20:00Z")
    add_lab_result(
        store,
        actor=ACTOR,
        order_id=lab["id"],
        analyte="WBC",
        value="15.2",
        resulted_by=clinic["veterinarian_id"],
        numeric_value=15.2,
        unit="10^9/L",
        reference_low=6.0,
        reference_high=17.0,
        resulted_at="2026-01-05T11:00:00Z",
    )
    close_visit(store, actor=ACTOR, visit_id=visit_id, ended_at="2026-01-05T11:30:00Z")
    return visit_id


def normalised(value: Any) -> Any:
    """Bundle with source-row identities erased: semantic content only."""
    if isinstance(value, dict):
        return {
            key: (
                "ID"
                if key == "id" and re.fullmatch(r"[a-z-]*-?\d+", str(item))
                else normalised(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return (
            sorted(
                (normalised(item) for item in value),
                key=lambda item: json.dumps(item, sort_keys=True, default=str),
            )
            if value and isinstance(value[0], dict) and "fullUrl" in value[0]
            else [normalised(item) for item in value]
        )
    if isinstance(value, str):
        return re.sub(r"urn:pawkeeper:(?:[a-z-]+:)+\d+", "urn:pawkeeper:ID", value)
    return value


def test_export_is_deterministic_valid_and_references_resolve(
    store: Store, clinic: dict[str, int]
) -> None:
    seed_record(store, clinic)
    first = export_bundle(store, animal_id=clinic["animal_id"])
    second = export_bundle(store, animal_id=clinic["animal_id"])
    assert bundle_text(first) == bundle_text(second)
    resources = validate_bundle(first)
    types = [resource["resourceType"] for resource in resources]
    assert types.count("Patient") == 1
    expected = "Organization RelatedPerson Practitioner Encounter Condition"
    expected += " Immunization Observation MedicationRequest"
    assert set(expected.split()) <= set(types), types


def test_round_trip_into_shifted_database_is_semantically_equal(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    seed_record(store, clinic)
    bundle = export_bundle(store, animal_id=clinic["animal_id"])
    with Store(tmp_path / "target.db") as target:
        # Pre-existing rows shift every imported id away from the source.
        other = create_owner(target, actor=ACTOR, full_name="Other", email="other@example.com")
        create_animal(
            target, actor=ACTOR, owner_id=other["id"], name="Pip", species="cat", sex="male"
        )
        create_staff(
            target, actor=ACTOR, full_name="Nurse", role="nurse", email="nurse@example.com"
        )
        result = import_bundle(target, actor=ACTOR, bundle=bundle)
        assert result["failed"] == 0, result["errors"]
        animal_url = next(
            entry["fullUrl"]
            for entry in bundle["entry"]
            if entry["resource"]["resourceType"] == "Patient"
        )
        reexported = export_bundle(target, animal_id=result["mapping"][animal_url])
    assert normalised(reexported) == normalised(bundle)


def test_unknown_type_field_and_dangling_reference_refuse(
    store: Store, clinic: dict[str, int]
) -> None:
    seed_record(store, clinic)
    bundle = export_bundle(store, animal_id=clinic["animal_id"])

    unknown_type = copy.deepcopy(bundle)
    unknown_type["entry"][0]["resource"]["resourceType"] = "Device"
    with pytest.raises(ValidationError, match="unknown resourceType"):
        validate_bundle(unknown_type)

    unknown_field = copy.deepcopy(bundle)
    unknown_field["entry"][0]["resource"]["surprise"] = True
    with pytest.raises(ValidationError, match="unknown field"):
        validate_bundle(unknown_field)

    dangling = copy.deepcopy(bundle)
    patient = next(
        entry["resource"]
        for entry in dangling["entry"]
        if entry["resource"]["resourceType"] == "Patient"
    )
    patient["link"] = [{"other": {"reference": "urn:pawkeeper:owner:999"}}]
    with pytest.raises(ValidationError, match="not in the bundle"):
        validate_bundle(dangling)


@pytest.mark.skipif(sys.platform == "win32", reason="Unix file permissions")
def test_file_export_is_private_and_validate_import_via_cli(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    seed_record(store, clinic)
    out = tmp_path / "bundle.json"
    summary = export_bundle_file(store, animal_id=clinic["animal_id"], out_path=str(out))
    assert summary["entries"] > 5
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    checked = validate_bundle_file(store, in_path=str(out))
    assert checked["valid"] is True
    assert checked["resource_types"]["Patient"] == 1

    target = tmp_path / "cli.db"
    assert run_cli_as(target, ACTOR, "init") == 0
    assert run_cli_as(target, ACTOR, "bundle", "validate", "--in", str(out)) == 0
    assert run_cli_as(target, ACTOR, "bundle", "import", "--in", str(out)) == 0
    # Re-import is idempotent by natural key: skipped, not duplicated.
    assert run_cli_as(target, ACTOR, "bundle", "import", "--in", str(out)) == 0


def test_partial_import_reports_failure_and_cli_exits_1(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    visit_id = seed_record(store, clinic)
    invoice = create_invoice(store, actor=ACTOR, visit_id=visit_id)
    add_invoice_line(
        store, actor=ACTOR, invoice_id=invoice["id"], description="consult", unit_price="50.00"
    )
    issue_invoice(store, actor="manager", invoice_id=invoice["id"])
    out = tmp_path / "bundle.json"
    export_bundle_file(store, animal_id=clinic["animal_id"], out_path=str(out))
    bundle = json.loads(out.read_text(encoding="utf-8"))
    assert any(entry["resource"]["resourceType"] == "Invoice" for entry in bundle["entry"]), [
        entry["resource"]["resourceType"] for entry in bundle["entry"]
    ]

    target = tmp_path / "target.db"
    assert run_cli_as(target, ACTOR, "init") == 0
    # The invoice is exported for the record and refused on import:
    # the rest commits and the answer is partial (exit 1), not success.
    assert run_cli_as(target, ACTOR, "bundle", "import", "--in", str(out)) == 1
    with Store(target) as opened:
        again = import_bundle_file(opened, actor=ACTOR, in_path=str(out))
    assert again["failed"] >= 1
    assert again["errors"][0]["error"] == "validation_error"


def test_malformed_bundle_files_refuse_typed(store: Store, tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValidationError, match="not valid JSON"):
        validate_bundle_file(store, in_path=str(bad))
    duplicate = tmp_path / "dup.json"
    duplicate.write_text('{"resourceType": "Bundle", "resourceType": "Bundle"}', encoding="utf-8")
    with pytest.raises(ValidationError, match="duplicate JSON key"):
        validate_bundle_file(store, in_path=str(duplicate))
    with pytest.raises(ValidationError, match="cannot read"):
        validate_bundle_file(store, in_path=str(tmp_path / "missing.json"))


def test_since_and_branch_filters_keep_bundle_valid(store: Store, clinic: dict[str, int]) -> None:
    seed_record(store, clinic)
    recent = export_bundle(store, animal_id=clinic["animal_id"], since="2026-01-05T10:12:00Z")
    validate_bundle(recent)
    types = [entry["resource"]["resourceType"] for entry in recent["entry"]]
    assert "Patient" in types
    assert "Condition" not in types or "Encounter" in types
    main = export_bundle(store, animal_id=clinic["animal_id"], branch="MAIN")
    validate_bundle(main)
    assert main["total"] >= 5
    with pytest.raises(Exception, match="branch|does not exist"):
        export_bundle(store, animal_id=clinic["animal_id"], branch="NOPE")
    with pytest.raises(Exception, match="does not exist"):
        export_bundle(store, animal_id=999)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda b: b.update(surprise=True),
        lambda b: b.update(resourceType="Patient"),
        lambda b: b.update(type="transaction"),
        lambda b: b.update(meta={"profile": []}),
        lambda b: b.update(entry=[]),
        lambda b: b.update(total=99),
        lambda b: b["entry"][1].update(fullUrl=b["entry"][0]["fullUrl"]),
        lambda b: b["entry"][0].update(fullUrl="https://example.com/x"),
        lambda b: b["entry"][0]["resource"].pop("name"),
        lambda b: b["entry"][0]["resource"].update(id=""),
        lambda b: b["entry"][0]["resource"].update(meta={}),
        lambda b: b["entry"][0]["resource"].update(
            extension=[{"url": "urn:other:x", "valueString": "y"}]
        ),
        lambda b: b["entry"][0]["resource"].update(
            extension=[{"url": "urn:pawkeeper:extension:nope", "valueString": "y"}]
        ),
        lambda b: b["entry"][0]["resource"].update(
            extension=[{"url": "urn:pawkeeper:extension:kind"}]
        ),
    ],
)
def test_validate_refuses_structural_mutations(
    store: Store, clinic: dict[str, int], mutate: Any
) -> None:
    seed_record(store, clinic)
    bundle = export_bundle(store, animal_id=clinic["animal_id"])
    mutate(bundle)
    with pytest.raises(ValidationError, match="invalid bundle"):
        validate_bundle(bundle)


def test_import_conflicts_are_partial_failures(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    seed_record(store, clinic)
    bundle = export_bundle(store, animal_id=clinic["animal_id"])
    owner = next(
        entry["resource"]
        for entry in bundle["entry"]
        if entry["resource"]["resourceType"] == "RelatedPerson"
    )
    owner["name"] = [{"text": "Someone Else"}]
    with Store(tmp_path / "target.db") as target:
        create_owner(target, actor=ACTOR, full_name="Ada Lovelace", email="ada@example.com")
        result = import_bundle(target, actor=ACTOR, bundle=bundle)
    assert result["failed"] >= 1
    assert any(error["error"] == "conflict" for error in result["errors"])


def test_import_creates_branch_organisation(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    create_branch(store, actor=ACTOR, code="EAST", name="East clinic")
    vet = create_staff(
        store,
        actor=ACTOR,
        full_name="East Vet",
        role="veterinarian",
        email="east@example.com",
        branch="EAST",
    )
    open_visit(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=vet["id"],
        started_at="2026-01-06T09:00:00Z",
        presenting_complaint="checkup",
    )
    bundle = export_bundle(store, animal_id=clinic["animal_id"])
    codes = [
        entry["resource"]["identifier"][0]["value"]
        for entry in bundle["entry"]
        if entry["resource"]["resourceType"] == "Organization"
        and entry["resource"].get("identifier")
    ]
    assert "EAST" in codes
    with Store(tmp_path / "target.db") as target:
        result = import_bundle(target, actor=ACTOR, bundle=bundle)
        assert result["failed"] == 0, result["errors"]
        row = target.connection.execute("SELECT name FROM branches WHERE code = 'EAST'").fetchone()
    assert row[0] == "East clinic"
