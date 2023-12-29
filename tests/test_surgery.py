"""Surgery scheduling: conflicts, checklist gate, lifecycle, discharge."""

from __future__ import annotations

import pytest

from vetora.branches import create_branch
from vetora.errors import ConflictError, InvalidStateError, ValidationError
from vetora.registry import create_animal, create_room, create_staff
from vetora.rota import publish_week, set_rota_enforcement
from vetora.rota_shifts import cancel_shift, create_shift
from vetora.scheduling import book_appointment
from vetora.store import Store
from vetora.surgery import list_cases, schedule_case, update_checklist
from vetora.surgery_lifecycle import advance_case, discharge_case, reschedule_case
from vetora.surgery_procedures import create_procedure, deactivate_procedure, list_procedures

ACTOR = "reception"


@pytest.fixture()
def theatre(store: Store, clinic: dict[str, int]) -> dict[str, int]:
    room = create_room(store, actor=ACTOR, name="Theatre 1", kind="surgery")
    surgeon2 = create_staff(
        store,
        actor=ACTOR,
        full_name="Edsger Dijkstra",
        role="veterinarian",
        email="edsger@example.com",
    )
    create_procedure(store, actor=ACTOR, code="SPAY", name="Spay", typical_duration_minutes=60)
    return {**clinic, "theatre_id": room["id"], "surgeon2_id": surgeon2["id"]}


def schedule(store: Store, ids: dict[str, int], **overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "actor": ACTOR,
        "animal_id": ids["animal_id"],
        "procedure_code": "SPAY",
        "surgeon_id": ids["veterinarian_id"],
        "anaesthetist_id": ids["nurse_id"],
        "theatre_room_id": ids["theatre_id"],
        "starts_at": "2026-02-01T09:00:00Z",
    }
    values.update(overrides)
    return schedule_case(store, **values)  # type: ignore[arg-type]


def test_schedule_uses_typical_duration_and_names(store: Store, theatre: dict[str, int]) -> None:
    case = schedule(store, theatre)
    assert case["status"] == "scheduled"
    assert case["ends_at"] == "2026-02-01T10:00:00Z"
    assert case["procedure_name"] == "Spay"
    assert case["owner_name"] == "Ada Lovelace"
    assert case["anaesthetist_role"] == "nurse"
    # Animal weight 8200g is on record, so only three items are missing.
    assert case["checklist_missing"] == ["fasting", "consent", "bloodwork"]
    assert case["effective_weight_grams"] == 8200
    assert [row["id"] for row in list_cases(store, status="scheduled")] == [case["id"]]
    assert list_cases(store, on_date="2026-02-02") == []


def test_procedure_catalogue_rules(store: Store, theatre: dict[str, int]) -> None:
    with pytest.raises(ConflictError, match="already exists"):
        create_procedure(store, actor=ACTOR, code="spay", name="Again", typical_duration_minutes=30)
    with pytest.raises(ValidationError, match="typical duration"):
        create_procedure(store, actor=ACTOR, code="X", name="X", typical_duration_minutes=2)
    deactivate_procedure(store, actor=ACTOR, code="SPAY")
    assert list_procedures(store, active_only=True) == []
    with pytest.raises(InvalidStateError, match="inactive"):
        schedule(store, theatre)
    with pytest.raises(InvalidStateError, match="already inactive"):
        deactivate_procedure(store, actor=ACTOR, code="SPAY")


def test_team_and_theatre_rules(store: Store, theatre: dict[str, int]) -> None:
    with pytest.raises(ValidationError, match="must differ from the surgeon"):
        schedule(store, theatre, anaesthetist_id=theatre["veterinarian_id"])
    receptionist = create_staff(
        store, actor=ACTOR, full_name="Rita", role="receptionist", email="rita@example.com"
    )
    with pytest.raises(ValidationError, match="veterinarian or nurse"):
        schedule(store, theatre, anaesthetist_id=receptionist["id"])
    with pytest.raises(ValidationError, match="not a veterinarian"):
        schedule(
            store, theatre, surgeon_id=theatre["nurse_id"], anaesthetist_id=theatre["surgeon2_id"]
        )
    with pytest.raises(ValidationError, match="surgery theatre"):
        schedule(store, theatre, theatre_room_id=theatre["room_id"])


def test_conflict_matrix_across_cases_and_appointments(
    store: Store, theatre: dict[str, int]
) -> None:
    schedule(store, theatre)
    other_animal = create_animal(
        store, actor=ACTOR, owner_id=theatre["owner_id"], name="Milo", species="cat"
    )
    theatre2 = create_room(store, actor=ACTOR, name="Theatre 2", kind="surgery")
    nurse2 = create_staff(
        store, actor=ACTOR, full_name="Nina", role="nurse", email="nina@example.com"
    )
    overlap = {"starts_at": "2026-02-01T09:30:00Z"}
    # Surgeon clash wins even though the theatre also clashes.
    with pytest.raises(ConflictError, match="surgeon is already booked by surgery case 1"):
        schedule(store, theatre, animal_id=other_animal["id"], **overlap)
    with pytest.raises(ConflictError, match="anaesthetist is already booked"):
        schedule(
            store,
            theatre,
            animal_id=other_animal["id"],
            surgeon_id=theatre["surgeon2_id"],
            theatre_room_id=theatre2["id"],
            **overlap,
        )
    with pytest.raises(ConflictError, match="theatre is already booked"):
        schedule(
            store,
            theatre,
            animal_id=other_animal["id"],
            surgeon_id=theatre["surgeon2_id"],
            anaesthetist_id=nurse2["id"],
            **overlap,
        )
    with pytest.raises(ConflictError, match="animal is already booked"):
        schedule(
            store,
            theatre,
            surgeon_id=theatre["surgeon2_id"],
            anaesthetist_id=nurse2["id"],
            theatre_room_id=theatre2["id"],
            **overlap,
        )
    # An appointment cannot take the surgeon or the animal either.
    with pytest.raises(ConflictError, match="veterinarian is already booked by surgery case 1"):
        book_appointment(
            store,
            actor=ACTOR,
            animal_id=other_animal["id"],
            veterinarian_id=theatre["veterinarian_id"],
            room_id=theatre["room_id"],
            starts_at="2026-02-01T09:15:00Z",
            duration_minutes=30,
            reason="check",
        )
    # Back-to-back at 10:00 is half-open and books fine.
    assert schedule(store, theatre, starts_at="2026-02-01T10:00:00Z")["status"] == "scheduled"
    # A booked appointment blocks a case for its veterinarian and animal.
    book_appointment(
        store,
        actor=ACTOR,
        animal_id=other_animal["id"],
        veterinarian_id=theatre["surgeon2_id"],
        room_id=theatre["room_id"],
        starts_at="2026-02-01T12:00:00Z",
        duration_minutes=30,
        reason="check",
    )
    with pytest.raises(ConflictError, match="surgeon is already booked by appointment"):
        schedule(
            store,
            theatre,
            surgeon_id=theatre["surgeon2_id"],
            anaesthetist_id=nurse2["id"],
            starts_at="2026-02-01T12:15:00Z",
        )


def test_cancelled_and_postponed_free_the_slot(store: Store, theatre: dict[str, int]) -> None:
    case = schedule(store, theatre)
    with pytest.raises(ValidationError, match="needs a reason"):
        advance_case(store, actor=ACTOR, case_id=int(case["id"]), new_status="postponed")
    advance_case(
        store, actor=ACTOR, case_id=int(case["id"]), new_status="postponed", reason="owner ill"
    )
    replacement = schedule(store, theatre)
    assert replacement["id"] != case["id"]
    # Rescheduling the postponed case into the replacement's slot clashes.
    with pytest.raises(ConflictError, match="surgeon"):
        reschedule_case(
            store, actor=ACTOR, case_id=int(case["id"]), starts_at="2026-02-01T09:00:00Z"
        )
    moved = reschedule_case(
        store,
        actor=ACTOR,
        case_id=int(case["id"]),
        starts_at="2026-02-02T09:00:00Z",
        duration_minutes=45,
    )
    assert moved["status"] == "scheduled" and moved["ends_at"] == "2026-02-02T09:45:00Z"
    assert moved["status_reason"] is None


def complete_checklist(store: Store, case_id: int) -> None:
    update_checklist(
        store,
        actor=ACTOR,
        case_id=case_id,
        fasting_confirmed=True,
        consent_signed=True,
        bloodwork_done=True,
    )


def test_checklist_gate_and_lifecycle(store: Store, theatre: dict[str, int]) -> None:
    case = schedule(store, theatre)
    case_id = int(case["id"])
    with pytest.raises(InvalidStateError, match="cannot become anaesthetised"):
        advance_case(store, actor=ACTOR, case_id=case_id, new_status="anaesthetised")
    advance_case(
        store, actor=ACTOR, case_id=case_id, new_status="admitted", at="2026-02-01T08:30:00Z"
    )
    with pytest.raises(InvalidStateError, match="missing fasting, consent, bloodwork"):
        advance_case(store, actor=ACTOR, case_id=case_id, new_status="anaesthetised")
    update_checklist(
        store, actor=ACTOR, case_id=case_id, fasting_confirmed=True, consent_signed=True
    )
    with pytest.raises(InvalidStateError, match="missing bloodwork"):
        advance_case(store, actor=ACTOR, case_id=case_id, new_status="anaesthetised")
    update_checklist(store, actor=ACTOR, case_id=case_id, bloodwork_done=True, weight_grams=8100)
    for status in ("anaesthetised", "in_progress", "recovery"):
        assert (
            advance_case(store, actor=ACTOR, case_id=case_id, new_status=status)["status"] == status
        )
    with pytest.raises(InvalidStateError, match="checklist closes"):
        update_checklist(store, actor=ACTOR, case_id=case_id, fasting_confirmed=False)
    with pytest.raises(ValidationError, match="use discharge_case"):
        advance_case(store, actor=ACTOR, case_id=case_id, new_status="discharged")


def test_discharge_requires_recovery_instructions_and_follow_up_is_atomic(
    store: Store, theatre: dict[str, int]
) -> None:
    case = schedule(store, theatre)
    case_id = int(case["id"])
    with pytest.raises(InvalidStateError, match="only a case in recovery"):
        discharge_case(store, actor=ACTOR, case_id=case_id, instructions="rest")
    advance_case(store, actor=ACTOR, case_id=case_id, new_status="admitted")
    complete_checklist(store, case_id)
    for status in ("anaesthetised", "in_progress", "recovery"):
        advance_case(store, actor=ACTOR, case_id=case_id, new_status=status)
    with pytest.raises(ValidationError, match="must not be blank"):
        discharge_case(store, actor=ACTOR, case_id=case_id, instructions="  ")
    # A clashing follow-up rolls the discharge back entirely.
    book_appointment(
        store,
        actor=ACTOR,
        animal_id=theatre["animal_id"],
        veterinarian_id=theatre["surgeon2_id"],
        room_id=theatre["room_id"],
        starts_at="2026-02-08T09:00:00Z",
        duration_minutes=30,
        reason="other",
    )
    with pytest.raises(ConflictError, match="room is already booked"):
        discharge_case(
            store,
            actor=ACTOR,
            case_id=case_id,
            instructions="rest",
            follow_up_at="2026-02-08T09:00:00Z",
            follow_up_room_id=theatre["room_id"],
        )
    assert list_cases(store, status="recovery")[0]["id"] == case_id
    discharged = discharge_case(
        store,
        actor=ACTOR,
        case_id=case_id,
        instructions="rest and lead walks",
        outcome="complications",
        follow_up_at="2026-02-09T09:00:00Z",
        follow_up_room_id=theatre["room_id"],
    )
    assert discharged["status"] == "discharged"
    assert discharged["outcome"] == "complications"
    assert discharged["follow_up_appointment_id"] is not None
    reminder = store.connection.execute(
        "SELECT kind, entity_id, owner_id FROM reminders WHERE kind = 'surgery_followup'"
    ).fetchone()
    assert tuple(reminder) == ("surgery_followup", case_id, theatre["owner_id"])
    with pytest.raises(InvalidStateError, match="final"):
        advance_case(store, actor=ACTOR, case_id=case_id, new_status="cancelled", reason="too late")


def test_branch_and_rota_enforcement_for_the_whole_team(
    store: Store, theatre: dict[str, int]
) -> None:
    create_branch(store, actor=ACTOR, code="NORTH", name="North clinic")
    north_theatre = create_room(
        store, actor=ACTOR, name="Theatre N", kind="surgery", branch="NORTH"
    )
    with pytest.raises(ValidationError, match="surgeon .* based at branch MAIN"):
        schedule(store, theatre, theatre_room_id=north_theatre["id"])
    # Enforced rota: both surgeon and nurse anaesthetist need cover.
    set_rota_enforcement(store, actor=ACTOR, branch="NORTH", enabled=True)
    with pytest.raises(ConflictError, match="enforces its rota and veterinarian"):
        schedule(store, theatre, theatre_room_id=north_theatre["id"])
    surgeon_shift = create_shift(
        store,
        actor=ACTOR,
        staff_id=theatre["veterinarian_id"],
        starts_at="2026-02-01T08:00:00Z",
        ends_at="2026-02-01T12:00:00Z",
        branch="NORTH",
    )
    publish_week(store, actor=ACTOR, branch="NORTH", week_start="2026-01-26")
    with pytest.raises(ConflictError, match="enforces its rota and nurse"):
        schedule(store, theatre, theatre_room_id=north_theatre["id"])
    create_shift(
        store,
        actor=ACTOR,
        staff_id=theatre["nurse_id"],
        starts_at="2026-02-01T08:00:00Z",
        ends_at="2026-02-01T12:00:00Z",
        branch="NORTH",
    )
    case = schedule(store, theatre, theatre_room_id=north_theatre["id"])
    assert case["branch_code"] == "NORTH"
    # The covering shift cannot be cancelled under the booked case.
    with pytest.raises(InvalidStateError, match="1 surgery case"):
        cancel_shift(store, actor=ACTOR, shift_id=int(surgeon_shift["id"]), reason="sick")
