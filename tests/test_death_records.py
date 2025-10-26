"""General death records: manners, links, aftercare, future bookings."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from conftest import (
    ACTOR,
    create_second_animal,
    database_at_schema,
    err_cli_as,
    ok_json_as,
    quality_findings,
    seed_cli_clinic,
)
from vetora.body_care import arrange_body_care, list_body_care
from vetora.condolences import condolence_due, record_condolence
from vetora.death import get_death_record, list_death_records, record_death
from vetora.end_of_life import record_euthanasia
from vetora.end_of_life_reporting import branch_summary, death_summary, future_bookings
from vetora.errors import ConflictError, NotFoundError, ValidationError
from vetora.hospital import admit_animal, create_ward_cage, get_admission
from vetora.hospital_lifecycle import end_admission
from vetora.registry import get_animal
from vetora.results_end_of_life import DeathRecord, DeathSummaryRow, FutureBooking
from vetora.scheduling import book_appointment
from vetora.store import Store


def natural(store: Store, clinic: dict[str, int], **kw: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "manner": "natural",
        "died_at": "2026-05-01T10:00:00Z",
        "recorded_by": clinic["nurse_id"],
        **kw,
    }
    return dict(record_death(store, **values))


def admit(store: Store, clinic: dict[str, int], **kw: Any) -> dict[str, Any]:
    cage = create_ward_cage(
        store, actor=ACTOR, kind="standard", name=f"Ward {kw.get('animal_id', 1)}", capacity=2
    )
    values: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "cage_id": cage["id"],
        "attending_vet_id": clinic["veterinarian_id"],
        "reason": "vomiting",
        "admitted_at": "2026-05-01T08:00:00Z",
        **kw,
    }
    return dict(admit_animal(store, **values))


def test_natural_death_marks_deceased_and_drives_aftercare(
    store: Store, clinic: dict[str, int]
) -> None:
    record = natural(store, clinic, cause="heart failure", notes="died at home")
    assert set(record) == set(DeathRecord.__annotations__)
    assert record["manner"] == "natural" and record["branch_code"] == "MAIN"
    assert record["recorded_by_name"] == "Alan Turing"
    assert record["euthanasia_record_id"] is None and record["admission_id"] is None
    animal = get_animal(store, clinic["animal_id"])
    assert animal["deceased"] is True and animal["deceased_at"] == "2026-05-01T10:00:00Z"
    assert get_death_record(store, record["id"])["id"] == record["id"]
    assert [row["id"] for row in list_death_records(store, manner="natural")] == [record["id"]]
    assert list_death_records(store, manner="unknown") == []
    assert list_death_records(store, from_date="2026-05-01", to_date="2026-05-31")
    assert list_death_records(store, from_date="2026-06-01", to_date="2026-06-30") == []
    # Body care and condolences work for any manner, not only euthanasia.
    care = arrange_body_care(
        store,
        actor=ACTOR,
        death_record_id=record["id"],
        arrangement_type="burial",
        arranged_at="2026-05-01T11:00:00Z",
    )
    assert care["manner"] == "natural" and care["died_at"] == "2026-05-01T10:00:00Z"
    assert [row["id"] for row in list_body_care(store, death_record_id=record["id"])] == [
        care["id"]
    ]
    due = condolence_due(store, as_of="2026-05-09")
    assert [row["id"] for row in due] == [record["id"]] and due[0]["manner"] == "natural"
    record_condolence(
        store,
        actor=ACTOR,
        death_record_id=record["id"],
        channel="phone",
        sent_by=clinic["nurse_id"],
        sent_at="2026-05-03T09:00:00Z",
    )
    assert condolence_due(store, as_of="2026-06-01") == []
    summary = branch_summary(store)[0]
    assert summary["deaths"] == 1 and summary["burials"] == 1
    assert summary["condolences_sent"] == 1 and summary["deaths_without_condolence"] == 0
    with pytest.raises(ConflictError, match="already has a death record"):
        natural(store, clinic, manner="unknown")
    with pytest.raises(NotFoundError, match="death record 99"):
        get_death_record(store, 99)


def test_death_rules(store: Store, clinic: dict[str, int]) -> None:
    with pytest.raises(ValidationError, match="manner"):
        natural(store, clinic, manner="accident")
    with pytest.raises(ValidationError, match="euthanasia record"):
        natural(store, clinic, manner="euthanasia")
    with pytest.raises(ValidationError, match="must not be in the future"):
        natural(store, clinic, died_at="2999-05-01T10:00:00Z")
    with pytest.raises(ValidationError, match="requires --admission-id"):
        natural(store, clinic, manner="inpatient")
    with pytest.raises(ValidationError, match="only an inpatient death links"):
        natural(store, clinic, admission_id=1)
    with pytest.raises(NotFoundError, match="admission 99"):
        natural(store, clinic, manner="inpatient", admission_id=99)
    # Euthanasia after a natural death refuses and rolls back both writes.
    natural(store, clinic)
    with pytest.raises(ConflictError, match="already has a death record"):
        record_euthanasia(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            attending_staff_id=clinic["veterinarian_id"],
            consent_reference="C-1",
            consent_recorded_by=clinic["nurse_id"],
            consent_at="2026-05-02T09:00:00Z",
            performed_at="2026-05-02T10:00:00Z",
            reason_category="trauma",
        )
    count = store.connection.execute("SELECT COUNT(*) FROM euthanasia_records").fetchone()[0]
    assert count == 0


def test_inpatient_death_links_and_closes_admission(store: Store, clinic: dict[str, int]) -> None:
    admission = admit(store, clinic)
    other = create_second_animal(store, clinic)
    with pytest.raises(ValidationError, match="different animal"):
        natural(
            store, clinic, animal_id=other["id"], manner="inpatient", admission_id=admission["id"]
        )
    with pytest.raises(ValidationError, match="before admission"):
        natural(
            store,
            clinic,
            manner="inpatient",
            admission_id=admission["id"],
            died_at="2026-05-01T07:00:00Z",
        )
    record = natural(
        store,
        clinic,
        manner="inpatient",
        admission_id=admission["id"],
        died_at="2026-05-01T12:00:00Z",
        cause="sepsis",
    )
    assert record["admission_id"] == admission["id"]
    closed = get_admission(store, admission["id"])
    assert closed["status"] == "deceased" and closed["discharged_at"] == "2026-05-01T12:00:00Z"
    assert closed["outcome_reason"] == "sepsis"
    assert get_animal(store, clinic["animal_id"])["deceased"] is True


def test_hospital_deceased_exit_creates_death_record(store: Store, clinic: dict[str, int]) -> None:
    admission = admit(store, clinic)
    end_admission(
        store,
        actor=ACTOR,
        admission_id=admission["id"],
        new_status="deceased",
        reason="cardiac arrest",
        at="2026-05-01T12:00:00Z",
    )
    deaths = list_death_records(store, animal_id=clinic["animal_id"])
    assert len(deaths) == 1
    assert deaths[0]["manner"] == "inpatient" and deaths[0]["admission_id"] == admission["id"]
    assert deaths[0]["cause"] == "cardiac arrest"
    assert deaths[0]["recorded_by"] == clinic["veterinarian_id"]
    assert get_animal(store, clinic["animal_id"])["deceased_at"] == "2026-05-01T12:00:00Z"
    # A death already recorded links instead of conflicting on exit.
    other = create_second_animal(store, clinic)
    second = admit(store, clinic, animal_id=other["id"])
    natural(store, clinic, animal_id=other["id"], manner="unknown")
    ended = end_admission(
        store,
        actor=ACTOR,
        admission_id=second["id"],
        new_status="deceased",
        reason="found dead",
        at="2026-05-01T13:00:00Z",
    )
    assert ended["status"] == "deceased"
    assert len(list_death_records(store, animal_id=other["id"])) == 1


def test_summary_and_future_bookings(store: Store, clinic: dict[str, int]) -> None:
    book_appointment(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=clinic["veterinarian_id"],
        room_id=clinic["room_id"],
        starts_at="2026-05-10T10:00:00Z",
        duration_minutes=30,
        reason="checkup",
    )
    natural(store, clinic)
    rows = future_bookings(store, as_of="2026-05-02T00:00:00Z")
    assert len(rows) == 1 and set(rows[0]) == set(FutureBooking.__annotations__)
    assert rows[0]["booking_kind"] == "appointment" and rows[0]["status"] == "booked"
    assert rows[0]["branch_code"] == "MAIN" and rows[0]["manner"] == "natural"
    # Never auto-cancelled: the booking is still booked afterwards.
    status = store.connection.execute("SELECT status FROM appointments WHERE id = 1").fetchone()
    assert status[0] == "booked"
    assert future_bookings(store, as_of="2026-05-11T00:00:00Z") == []
    findings = quality_findings(store, "deceased_future_booking", as_of="2026-05-02T12:00:00Z")
    assert len(findings) == 1 and findings[0]["entity"] == "appointment"
    assert findings[0]["branch_code"] == "MAIN"
    assert "cancel it explicitly" in str(findings[0]["detail"])
    summary = death_summary(store)
    assert set(summary[0]) == set(DeathSummaryRow.__annotations__)
    by_manner = {row["manner"]: row["deaths"] for row in summary}
    assert by_manner == {
        "euthanasia": 0,
        "natural": 1,
        "inpatient": 0,
        "dead_on_arrival": 0,
        "unknown": 0,
    }
    may = death_summary(store, from_date="2026-05-01", to_date="2026-05-31")
    assert sum(row["deaths"] for row in may) == 1
    june = death_summary(store, from_date="2026-06-01", to_date="2026-06-30")
    assert sum(row["deaths"] for row in june) == 0


def test_migration_35_backfills_euthanasia_deaths(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    connection = database_at_schema(path, 34)
    stamp = "2026-05-01T10:00:00Z"
    rows = [
        (
            "INSERT INTO owners (id, full_name, email, created_at) VALUES (1, 'Ada', 'a@x.io', ?)",
            (stamp,),
        ),
        (
            "INSERT INTO animals (id, owner_id, name, species, sex, neutered, created_at)"
            " VALUES (1, 1, 'Biscuit', 'dog', 'female', 1, ?)",
            (stamp,),
        ),
        (
            "INSERT INTO staff (id, branch_id, full_name, role, email, active, created_at)"
            " VALUES (1, 1, 'Grace', 'veterinarian', 'g@x.io', 1, ?)",
            (stamp,),
        ),
        (
            "INSERT INTO euthanasia_records (id, animal_id, owner_id, branch_id,"
            " attending_staff_id, consent_reference, consent_recorded_by, consent_at,"
            " performed_at, reason_category, reason_notes, owner_present, created_by,"
            " created_at) VALUES (7, 1, 1, 1, 1, 'C-1', 1, '2026-05-01T09:00:00Z', ?,"
            " 'terminal_illness', 'metastatic', 1, 'reception', ?)",
            (stamp, stamp),
        ),
        (
            "INSERT INTO body_care_arrangements (id, euthanasia_record_id,"
            " arrangement_type, status, arranged_at, created_by, created_at)"
            " VALUES (3, 7, 'burial', 'arranged', '2026-05-01T11:00:00Z', 'reception', ?)",
            (stamp,),
        ),
        (
            "INSERT INTO condolence_communications (id, euthanasia_record_id, owner_id,"
            " channel, sent_at, sent_by, created_by, created_at)"
            " VALUES (4, 7, 1, 'post', '2026-05-04T09:00:00Z', 1, 'reception', ?)",
            (stamp,),
        ),
    ]
    for sql, params in rows:
        connection.execute(sql, params)
    connection.commit()
    connection.close()
    with Store(path) as upgraded:
        assert upgraded.schema_version == 35
        deaths = list_death_records(upgraded)
        assert len(deaths) == 1
        assert deaths[0]["manner"] == "euthanasia" and deaths[0]["euthanasia_record_id"] == 7
        assert deaths[0]["died_at"] == stamp and deaths[0]["cause"] == "terminal_illness"
        assert deaths[0]["notes"] == "metastatic" and deaths[0]["recorded_by"] == 1
        care = list_body_care(upgraded)
        assert care[0]["id"] == 3 and care[0]["death_record_id"] == deaths[0]["id"]
        assert get_animal(upgraded, 1)["deceased"] is True
        condolence = upgraded.connection.execute(
            "SELECT death_record_id FROM condolence_communications WHERE id = 4"
        ).fetchone()
        assert condolence[0] == deaths[0]["id"]


def test_cli_death_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    seed_cli_clinic(db)

    def run(*argv: str) -> Any:
        return ok_json_as(db, ACTOR, capsys, *argv)

    record = run(
        "death",
        "record",
        "--animal-id",
        "1",
        "--manner",
        "dead_on_arrival",
        "--died-at",
        "2026-05-01T10:00:00Z",
        "--recorded-by",
        "1",
        "--cause",
        "road traffic accident",
    )
    assert record["manner"] == "dead_on_arrival" and record["id"] == 1
    assert run("death", "show", "1")["animal_name"] == "Biscuit"
    assert len(run("death", "list", "--manner", "dead_on_arrival")) == 1
    summary = run("death", "summary")
    assert sum(row["deaths"] for row in summary) == 1
    assert run("death", "future-bookings", "--as-of", "2026-05-02T00:00:00Z") == []
    code, err = err_cli_as(
        db,
        ACTOR,
        capsys,
        "death",
        "record",
        "--animal-id",
        "1",
        "--manner",
        "natural",
        "--died-at",
        "2026-05-02T10:00:00Z",
        "--recorded-by",
        "1",
    )
    assert code == 1 and "already has a death record" in err
    code, _err = err_cli_as(db, ACTOR, capsys, "death", "show", "99")
    assert code == 1
