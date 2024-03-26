"""Quality command suite: catalogue, filters, exit codes, integrations."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.conftest import ACTOR, QUALITY_AS_OF, book_clinic_appointment

from vetora.branches import create_branch
from vetora.cli import main
from vetora.errors import ValidationError
from vetora.health import health_report
from vetora.permissions import create_actor, set_strict_actor
from vetora.quality import ALL_CHECKS, list_checks, run_quality
from vetora.quality_repairs import REPAIRABLE_CODES
from vetora.quality_types import SEVERITIES
from vetora.registry import create_animal, create_owner, create_room, create_staff
from vetora.reporting import operations_summary
from vetora.store import Store


def seed_clinic(store: Store) -> dict[str, int]:
    owner = create_owner(
        store, actor=ACTOR, full_name="Ada", email="ada@example.com", phone="5550102030"
    )
    animal = create_animal(
        store,
        actor=ACTOR,
        owner_id=int(owner["id"]),
        name="Biscuit",
        species="dog",
        breed="collie",
        birth_date="2022-01-01",
        microchip="123",
        weight_grams=8000,
    )
    vet = create_staff(
        store,
        actor=ACTOR,
        full_name="Grace",
        role="veterinarian",
        email="grace@example.com",
    )
    room = create_room(store, actor=ACTOR, name="Consult 1", kind="consult")
    return {
        "owner_id": int(owner["id"]),
        "animal_id": int(animal["id"]),
        "veterinarian_id": int(vet["id"]),
        "room_id": int(room["id"]),
        "nurse_id": 0,
    }


def test_catalogue_invariants() -> None:
    codes = [spec.code for spec in ALL_CHECKS]
    assert len(codes) == len(set(codes)) >= 45
    for spec in ALL_CHECKS:
        assert spec.severity in SEVERITIES
        assert (spec.sql is None) != (spec.probe is None), spec.code
        assert spec.description
    assert {spec.code for spec in ALL_CHECKS if spec.repairable} == set(REPAIRABLE_CODES)
    catalogue = list_checks()
    assert {row["code"] for row in catalogue} == set(codes)
    assert catalogue[0]["severity"] == "error"


def test_run_quality_filters_and_summary(store: Store) -> None:
    clinic = seed_clinic(store)
    book_clinic_appointment(store, clinic, starts_at="2026-05-01T10:00:00Z")
    create_branch(store, actor=ACTOR, code="NORTH", name="North")
    result = run_quality(store, as_of=QUALITY_AS_OF)
    assert result["by_code"]["appointment_booked_past"] == 1
    assert result["warning_count"] >= 1
    assert result["by_severity"]["warning"] == result["warning_count"]
    assert result["total"] == sum(result["by_code"].values())
    assert len(result["checks_run"]) == len(ALL_CHECKS)

    only = run_quality(
        store, as_of=QUALITY_AS_OF, checks=["appointment_booked_past", "owner_no_contact"]
    )
    assert only["checks_run"] == ["owner_no_contact", "appointment_booked_past"] or set(
        only["checks_run"]
    ) == {"appointment_booked_past", "owner_no_contact"}
    assert {f["code"] for f in only["findings"]} == {"appointment_booked_past"}

    errors = run_quality(store, as_of=QUALITY_AS_OF, severities=["error"])
    assert all(f["severity"] == "error" for f in errors["findings"])
    assert "appointment_booked_past" not in errors["checks_run"]

    # Branch filter: scoped checks run, unscoped are excluded rather
    # than attributed to NORTH; the MAIN appointment is filtered out.
    north = run_quality(store, as_of=QUALITY_AS_OF, branch="NORTH")
    assert north["branch"] == "NORTH"
    assert "owner_no_contact" not in north["checks_run"]
    assert north["by_code"].get("appointment_booked_past", 0) == 0
    main_branch = run_quality(store, as_of=QUALITY_AS_OF, branch="MAIN")
    assert main_branch["by_code"]["appointment_booked_past"] == 1
    assert main_branch["findings"][0]["branch_code"] == "MAIN"


def test_run_quality_bad_input_is_exit_2(store: Store) -> None:
    with pytest.raises(ValidationError) as caught:
        run_quality(store, checks=["nope"])
    assert caught.value.exit_status == 2
    with pytest.raises(ValidationError):
        run_quality(store, severities=["fatal"])
    with pytest.raises(ValidationError):
        run_quality(store, as_of="2026-06-01")
    with pytest.raises(ValidationError):
        run_quality(store, claim_ageing_days=0)


def test_quality_cli_exit_codes_text_and_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "clinic.db"
    assert main(["--db", str(db), "init"]) == 0
    capsys.readouterr()
    # Clean database: exit 0, JSON summary present.
    assert main(["--db", str(db), "--json", "quality", "check", "--as-of", QUALITY_AS_OF]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["total"] == 0 and payload["error_count"] == 0
    # Catalogue lists every check in text mode.
    assert main(["--db", str(db), "quality", "list-checks"]) == 0
    assert "appointment_overlap" in capsys.readouterr().out
    # Unknown check is unusable input: exit 2, typed error on stderr.
    assert main(["--db", str(db), "--json", "quality", "check", "--check", "nope"]) == 2
    assert json.loads(capsys.readouterr().err)["error"] == "validation_error"

    with Store(db) as store:
        clinic = seed_clinic(store)
        book_clinic_appointment(store, clinic, starts_at="2026-05-01T10:00:00Z")
    # Warning-only findings still answer successfully (exit 0).
    assert (
        main(
            [
                "--db",
                str(db),
                "--json",
                "quality",
                "check",
                "--as-of",
                QUALITY_AS_OF,
                "--check",
                "appointment_booked_past",
            ]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["warning_count"] == 1 and payload["error_count"] == 0
    # An error-severity finding is a negative answer: exit 1.
    with Store(db) as store:
        # Overlap is refused by booking; raw corruption for the test.
        store.connection.execute(
            "INSERT INTO appointments (animal_id, veterinarian_id, room_id, starts_at,"
            " ends_at, reason, status, created_at) VALUES (?, ?, ?, ?, ?, 'x', 'booked', ?)",
            (
                clinic["animal_id"],
                clinic["veterinarian_id"],
                clinic["room_id"],
                "2026-05-01T10:15:00Z",
                "2026-05-01T10:45:00Z",
                "2026-05-01T09:00:00Z",
            ),
        )
    assert (
        main(
            [
                "--db",
                str(db),
                "quality",
                "check",
                "--as-of",
                QUALITY_AS_OF,
                "--check",
                "appointment_overlap",
            ]
        )
        == 1
    )
    assert "appointment_overlap" in capsys.readouterr().out


def test_quality_cli_repair_dry_run_and_apply(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "clinic.db"
    assert main(["--db", str(db), "init"]) == 0
    capsys.readouterr()
    with Store(db) as store:
        store.connection.execute(
            "INSERT INTO reminders (kind, entity, entity_id, due_at, message,"
            " dedupe_key, status, created_at) VALUES ('custom', 'custom', 1,"
            " '2026-05-01T09:00:00Z', 'ring owner', 'custom:1', 'pending',"
            " '2026-05-01T09:00:00Z')"
        )
    argv = [
        "--db",
        str(db),
        "--actor",
        "manager",
        "--json",
        "quality",
        "repair",
        "--check",
        "reminder_overdue_unsent",
        "--as-of",
        QUALITY_AS_OF,
    ]
    assert main(argv) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["dry_run"] is True and payload["candidate_count"] == 1
    assert main([*argv, "--apply"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["dry_run"] is False and payload["repaired"] == 1
    # Non-repairable check via CLI is exit 2.
    assert (
        main(
            [
                "--db",
                str(db),
                "--actor",
                "manager",
                "quality",
                "repair",
                "--check",
                "appointment_booked_past",
            ]
        )
        == 2
    )
    capsys.readouterr()


def test_health_and_summary_carry_quality_counts(store: Store) -> None:
    clinic = seed_clinic(store)
    book_clinic_appointment(store, clinic, starts_at="2026-05-01T10:00:00Z")
    health = health_report(store)
    # Stale data is reported, but health stays ok: it judges the
    # database, not the tidiness of the diary.
    assert health["status"] == "ok"
    assert health["quality_warning_count"] >= 1
    summary = operations_summary(store, on_date="2026-06-01")
    assert summary["quality_warning_count"] >= 1
    assert summary["quality_error_count"] == 0


def test_quality_permissions_strict_mode(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "clinic.db"
    assert main(["--db", str(db), "init"]) == 0
    capsys.readouterr()
    with Store(db) as store:
        create_actor(store, actor="bootstrap", name="boss", role="admin")
        create_actor(store, actor="boss", name="mgr", role="manager")
        create_actor(store, actor="boss", name="desk", role="receptionist")
        set_strict_actor(store, actor="boss", enabled=True)
    # Reads are open to any actor; repair is manager-only in strict mode.
    assert main(["--db", str(db), "--actor", "desk", "quality", "check"]) == 0
    capsys.readouterr()
    assert (
        main(
            [
                "--db",
                str(db),
                "--actor",
                "desk",
                "quality",
                "repair",
                "--check",
                "reminder_overdue_unsent",
            ]
        )
        == 1
    )
    capsys.readouterr()
    assert (
        main(
            [
                "--db",
                str(db),
                "--actor",
                "mgr",
                "quality",
                "repair",
                "--check",
                "reminder_overdue_unsent",
            ]
        )
        == 0
    )
    capsys.readouterr()
