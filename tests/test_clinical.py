import pytest
from tests.conftest import ACTOR

from vetora.clinical import (
    add_diagnosis,
    add_treatment,
    close_visit,
    list_visits,
    open_visit,
    set_diagnosis_status,
    set_treatment_status,
    visit_record,
)
from vetora.errors import ConflictError, InvalidStateError, ValidationError
from vetora.scheduling import book_appointment, change_status
from vetora.store import Store
from vetora.vaccinations import record_vaccination, vaccinations_due


def open_for(store: Store, clinic: dict[str, int]) -> dict[str, object]:
    return open_visit(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=clinic["veterinarian_id"],
        started_at="2026-01-05T10:05:00Z",
        presenting_complaint="limping on left hind leg",
        weight_grams=8100,
    )


def test_visit_lifecycle_and_record(store: Store, clinic: dict[str, int]) -> None:
    visit = open_for(store, clinic)
    assert visit["status"] == "open"
    diagnosis = add_diagnosis(
        store,
        actor=ACTOR,
        visit_id=int(visit["id"]),
        code="m25.5",
        description="joint pain",
        severity="mild",
    )
    assert diagnosis["code"] == "M25.5"
    with pytest.raises(ConflictError):
        add_diagnosis(
            store, actor=ACTOR, visit_id=int(visit["id"]), code="M25.5", description="again"
        )
    treatment = add_treatment(
        store,
        actor=ACTOR,
        visit_id=int(visit["id"]),
        kind="imaging",
        description="hip radiograph",
        price_code="IMG-HIP",
    )
    # Planned treatment blocks closing; completing it unblocks.
    with pytest.raises(InvalidStateError, match="planned"):
        close_visit(store, actor=ACTOR, visit_id=int(visit["id"]), ended_at="2026-01-05T10:40:00Z")
    done = set_treatment_status(
        store,
        actor=ACTOR,
        treatment_id=int(treatment["id"]),
        status="done",
        performed_by=clinic["nurse_id"],
        performed_at="2026-01-05T10:30:00Z",
    )
    assert done["performed_at"] == "2026-01-05T10:30:00Z"
    with pytest.raises(InvalidStateError, match="final"):
        set_treatment_status(
            store, actor=ACTOR, treatment_id=int(treatment["id"]), status="cancelled"
        )
    resolved = set_diagnosis_status(
        store, actor=ACTOR, diagnosis_id=int(diagnosis["id"]), status="resolved"
    )
    assert resolved["status"] == "resolved"
    closed = close_visit(
        store, actor=ACTOR, visit_id=int(visit["id"]), ended_at="2026-01-05T10:45:00Z"
    )
    assert closed["status"] == "closed"
    record = visit_record(store, int(visit["id"]))
    assert [d["code"] for d in record["diagnoses"]] == ["M25.5"]
    assert record["treatments"][0]["status"] == "done"
    with pytest.raises(InvalidStateError, match="closed"):
        add_treatment(store, actor=ACTOR, visit_id=int(visit["id"]), kind="other", description="x")
    assert [v["id"] for v in list_visits(store, status="closed")] == [visit["id"]]


def test_visit_must_match_checked_in_appointment(store: Store, clinic: dict[str, int]) -> None:
    appointment = book_appointment(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=clinic["veterinarian_id"],
        room_id=clinic["room_id"],
        starts_at="2026-01-05T10:00:00Z",
        duration_minutes=30,
        reason="limp",
    )
    with pytest.raises(InvalidStateError, match="check it in"):
        open_visit(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            veterinarian_id=clinic["veterinarian_id"],
            started_at="2026-01-05T10:05:00Z",
            presenting_complaint="limp",
            appointment_id=int(appointment["id"]),
        )
    change_status(
        store, actor=ACTOR, appointment_id=int(appointment["id"]), new_status="checked_in"
    )
    visit = open_visit(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=clinic["veterinarian_id"],
        started_at="2026-01-05T10:05:00Z",
        presenting_complaint="limp",
        appointment_id=int(appointment["id"]),
    )
    assert visit["appointment_id"] == appointment["id"]
    with pytest.raises(ConflictError):
        open_visit(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            veterinarian_id=clinic["veterinarian_id"],
            started_at="2026-01-05T10:10:00Z",
            presenting_complaint="limp again",
            appointment_id=int(appointment["id"]),
        )


def test_visit_validation(store: Store, clinic: dict[str, int]) -> None:
    with pytest.raises(ValidationError, match="not a veterinarian"):
        open_visit(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            veterinarian_id=clinic["nurse_id"],
            started_at="2026-01-05T10:05:00Z",
            presenting_complaint="limp",
        )
    visit = open_for(store, clinic)
    with pytest.raises(ValidationError, match="before"):
        close_visit(store, actor=ACTOR, visit_id=int(visit["id"]), ended_at="2026-01-05T09:00:00Z")
    treatment = add_treatment(
        store, actor=ACTOR, visit_id=int(visit["id"]), kind="procedure", description="bandage"
    )
    with pytest.raises(ValidationError, match="performed by"):
        set_treatment_status(store, actor=ACTOR, treatment_id=int(treatment["id"]), status="done")


def test_vaccination_due_dates_use_latest_dose(store: Store, clinic: dict[str, int]) -> None:
    first = record_vaccination(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        vaccine="rabies",
        administered_on="2025-01-10",
        interval_days=365,
        administered_by=clinic["veterinarian_id"],
        batch="RB-1",
    )
    assert first["due_on"] == "2026-01-10"
    assert [row["vaccine"] for row in vaccinations_due(store, on_or_before="2026-01-10")] == [
        "rabies"
    ]
    record_vaccination(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        vaccine="rabies",
        administered_on="2026-01-09",
        interval_days=1095,
        administered_by=clinic["veterinarian_id"],
    )
    # The booster supersedes the old due date.
    assert vaccinations_due(store, on_or_before="2026-06-01") == []
    due = vaccinations_due(store, on_or_before="2029-01-10")
    assert due[0]["owner_email"] == "ada@example.com"
    with pytest.raises(ConflictError):
        record_vaccination(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            vaccine="rabies",
            administered_on="2026-01-09",
            interval_days=365,
            administered_by=clinic["veterinarian_id"],
        )
    with pytest.raises(ValidationError, match="interval"):
        record_vaccination(
            store,
            actor=ACTOR,
            animal_id=clinic["animal_id"],
            vaccine="distemper",
            administered_on="2026-01-09",
            interval_days=0,
            administered_by=clinic["veterinarian_id"],
        )
