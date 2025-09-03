"""End-of-life care: euthanasia, body care, condolences, reporting, CLI."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from conftest import (
    ACTOR,
    assert_export_only,
    create_inactive_veterinarian,
    create_second_animal,
    database_at_schema,
    err_cli_as,
    ok_json_as,
    seed_cli_clinic,
    seed_legacy_owner,
    table_names,
)
from vetora.boarding import create_kennel, reserve_stay
from vetora.body_care import (
    arrange_body_care,
    get_body_care,
    list_body_care,
    transition_body_care,
)
from vetora.branches import create_branch
from vetora.condolences import condolence_due, list_condolences, record_condolence
from vetora.end_of_life import (
    get_euthanasia_record,
    list_euthanasia_records,
    record_euthanasia,
)
from vetora.end_of_life_reporting import (
    ashes_overdue,
    branch_summary,
    collection_overdue,
    provider_summary,
)
from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from vetora.health import health_report
from vetora.home_visits import schedule_home_visit
from vetora.hospital import admit_animal, create_ward_cage
from vetora.registry import create_room, get_animal, list_animals
from vetora.results_end_of_life import (
    BodyCareArrangement,
    BranchEndOfLifeSummary,
    Condolence,
    CondolenceDue,
    EuthanasiaRecord,
    OverdueBodyCare,
    ProviderSummary,
)
from vetora.scheduling import book_appointment
from vetora.service_bookings import book_service
from vetora.services import create_service_area
from vetora.store import Store
from vetora.surgery import schedule_case
from vetora.surgery_procedures import create_procedure
from vetora.telemedicine import book_tele_consult
from vetora.waitlist import add_waitlist_entry


def death(store: Store, clinic: dict[str, int], **kw: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "attending_staff_id": clinic["veterinarian_id"],
        "consent_reference": "CONSENT-1",
        "consent_recorded_by": clinic["nurse_id"],
        "consent_at": "2026-05-01T09:00:00Z",
        "performed_at": "2026-05-01T10:00:00Z",
        "reason_category": "terminal_illness",
        **kw,
    }
    return dict(record_euthanasia(store, **values))


def arrange(store: Store, record_id: int, **kw: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "euthanasia_record_id": record_id,
        "arrangement_type": "individual_cremation",
        "provider_name": "Peaceful Paws",
        "arranged_at": "2026-05-01T11:00:00Z",
        **kw,
    }
    return dict(arrange_body_care(store, **values))


def move(store: Store, arrangement_id: int, status: str, **kw: Any) -> dict[str, Any]:
    return dict(
        transition_body_care(
            store, actor=ACTOR, arrangement_id=arrangement_id, new_status=status, **kw
        )
    )


def test_record_derives_owner_branch_and_marks_animal_deceased(
    store: Store, clinic: dict[str, int]
) -> None:
    assert get_animal(store, clinic["animal_id"])["deceased"] is False
    record = death(
        store,
        clinic,
        witness_staff_id=clinic["nurse_id"],
        owner_present=True,
        reason_notes="metastatic disease",
        method_notes="IV pentobarbital",
    )
    assert set(record) == set(EuthanasiaRecord.__annotations__)
    assert record["owner_id"] == clinic["owner_id"] and record["owner_name"] == "Ada Lovelace"
    assert record["branch_code"] == "MAIN" and record["attending_name"] == "Grace Hopper"
    assert record["consent_recorded_by_name"] == "Alan Turing"
    assert record["witness_name"] == "Alan Turing" and record["owner_present"] is True
    animal = get_animal(store, clinic["animal_id"])
    assert animal["deceased"] is True and animal["deceased_at"] == "2026-05-01T10:00:00Z"
    assert list_animals(store, owner_id=clinic["owner_id"])[0]["deceased"] is True
    assert get_euthanasia_record(store, record["id"])["id"] == record["id"]
    assert [row["id"] for row in list_euthanasia_records(store, branch="MAIN")] == [record["id"]]
    assert list_euthanasia_records(store, reason_category="trauma") == []
    assert list_euthanasia_records(store, animal_id=clinic["animal_id"])[0]["id"] == record["id"]
    with pytest.raises(ConflictError, match="already has a euthanasia record"):
        death(store, clinic, consent_reference="CONSENT-2")
    with pytest.raises(NotFoundError, match="euthanasia record 99"):
        get_euthanasia_record(store, 99)


def test_consent_and_attending_rules(store: Store, clinic: dict[str, int]) -> None:
    with pytest.raises(ValidationError, match="consent must be recorded at or before"):
        death(store, clinic, consent_at="2026-05-01T10:00:01Z")
    # Consent at the same instant as the act is recorded consent.
    same_instant = create_second_animal(store, clinic)
    record = death(
        store,
        clinic,
        animal_id=same_instant["id"],
        consent_at="2026-05-01T10:00:00Z",
    )
    assert record["animal_name"] == "Miso"
    with pytest.raises(ValidationError, match="must not be in the future"):
        death(store, clinic, performed_at="2999-05-01T10:00:00Z", consent_at="2999-05-01T09:00:00Z")
    with pytest.raises(ValidationError, match="reason category"):
        death(store, clinic, reason_category="old_age")
    with pytest.raises(ValidationError, match="witness must differ"):
        death(store, clinic, witness_staff_id=clinic["veterinarian_id"])
    with pytest.raises(ValidationError, match="not a veterinarian"):
        death(store, clinic, attending_staff_id=clinic["nurse_id"])
    inactive = create_inactive_veterinarian(store)
    with pytest.raises(InvalidStateError, match="inactive"):
        death(store, clinic, attending_staff_id=inactive["id"])
    with pytest.raises(InvalidStateError, match="inactive"):
        death(store, clinic, consent_recorded_by=inactive["id"])
    with pytest.raises(InvalidStateError, match="inactive"):
        death(store, clinic, witness_staff_id=inactive["id"])
    with pytest.raises(NotFoundError, match="animal 99"):
        death(store, clinic, animal_id=99)
    branch = create_branch(
        store, actor=ACTOR, code="NORTH", name="Northgate", timezone="Europe/London"
    )
    named = death(store, clinic, branch="NORTH")
    assert named["branch_id"] == branch["id"] and named["branch_code"] == "NORTH"


def test_deceased_animal_blocks_new_care(store: Store, clinic: dict[str, int]) -> None:
    death(store, clinic)
    animal_id = clinic["animal_id"]
    attempts: list[Any] = [
        lambda: book_appointment(
            store,
            actor=ACTOR,
            animal_id=animal_id,
            veterinarian_id=clinic["veterinarian_id"],
            room_id=clinic["room_id"],
            starts_at="2026-05-02T10:00:00Z",
            duration_minutes=30,
            reason="checkup",
        ),
        lambda: reserve_stay(
            store,
            actor=ACTOR,
            animal_id=animal_id,
            kennel_id=create_kennel(store, actor=ACTOR, name="Kennel 1", capacity=1)["id"],
            starts_at="2026-05-02T09:00:00Z",
            ends_at="2026-05-03T09:00:00Z",
        ),
        lambda: book_service(
            store,
            actor=ACTOR,
            animal_id=animal_id,
            area_id=create_service_area(
                store, actor=ACTOR, name="Grooming", kind="grooming", capacity=1
            )["id"],
            starts_at="2026-05-02T09:00:00Z",
            ends_at="2026-05-02T10:00:00Z",
        ),
        lambda: book_tele_consult(
            store,
            actor=ACTOR,
            animal_id=animal_id,
            veterinarian_id=clinic["veterinarian_id"],
            channel="video",
            starts_at="2026-05-02T10:00:00Z",
            duration_minutes=30,
            reason="skin check",
        ),
        lambda: schedule_home_visit(
            store,
            actor=ACTOR,
            animal_id=animal_id,
            staff_id=clinic["veterinarian_id"],
            scheduled_start="2026-05-02T10:00:00Z",
            scheduled_end="2026-05-02T11:00:00Z",
            reason="wound check",
            visit_address="1 Rose Lane",
        ),
        lambda: add_waitlist_entry(
            store,
            actor=ACTOR,
            animal_id=animal_id,
            earliest_at="2026-05-02T09:00:00Z",
            latest_at="2026-05-02T17:00:00Z",
            reason="checkup",
        ),
        lambda: admit_animal(
            store,
            actor=ACTOR,
            animal_id=animal_id,
            cage_id=create_ward_cage(
                store, actor=ACTOR, kind="standard", name="Cage 1", capacity=1
            )["id"],
            attending_vet_id=clinic["veterinarian_id"],
            reason="observation",
        ),
    ]
    create_procedure(store, actor=ACTOR, code="SPAY", name="Spay", typical_duration_minutes=60)
    theatre = create_room(store, actor=ACTOR, name="Theatre 1", kind="surgery")
    attempts.append(
        lambda: schedule_case(
            store,
            actor=ACTOR,
            animal_id=animal_id,
            procedure_code="SPAY",
            surgeon_id=clinic["veterinarian_id"],
            anaesthetist_id=clinic["nurse_id"],
            theatre_room_id=theatre["id"],
            starts_at="2026-05-02T09:00:00Z",
        )
    )
    for attempt in attempts:
        with pytest.raises(InvalidStateError, match="is deceased"):
            attempt()


def test_individual_cremation_lifecycle_and_ashes_return(
    store: Store, clinic: dict[str, int]
) -> None:
    record = death(store, clinic)
    care = arrange(
        store,
        record["id"],
        paw_print_requested=True,
        keepsake_requested=True,
        keepsake_description="fur clipping",
        fee="180.00",
    )
    assert set(care) == set(BodyCareArrangement.__annotations__)
    assert care["status"] == "arranged" and care["fee_cents"] == 18000 and care["fee"] == "180.00"
    assert care["paw_print_requested"] is True and care["keepsake_requested"] is True
    assert care["animal_name"] == "Biscuit" and care["branch_code"] == "MAIN"
    with pytest.raises(ConflictError, match="already has a body care arrangement"):
        arrange(store, record["id"])
    with pytest.raises(InvalidStateError, match="cannot become cremated"):
        move(store, care["id"], "cremated", at="2026-05-02T09:00:00Z")
    with pytest.raises(InvalidStateError, match="cannot become completed"):
        move(store, care["id"], "completed", at="2026-05-02T09:00:00Z")
    with pytest.raises(ValidationError, match="ashes return details"):
        move(store, care["id"], "collected_by_provider", ashes_returned_to="Ada")
    collected = move(store, care["id"], "collected_by_provider", at="2026-05-02T09:00:00Z")
    assert collected["collected_at"] == "2026-05-02T09:00:00Z"
    with pytest.raises(InvalidStateError, match="cannot predate"):
        move(store, care["id"], "cremated", at="2026-05-02T08:00:00Z")
    cremated = move(store, care["id"], "cremated", at="2026-05-03T09:00:00Z")
    assert cremated["cremated_at"] == "2026-05-03T09:00:00Z"
    returned = move(
        store,
        care["id"],
        "ashes_returned",
        at="2026-05-06T09:00:00Z",
        ashes_return_method="collected_by_client",
        ashes_returned_to="Ada Lovelace",
    )
    assert returned["ashes_returned_at"] == "2026-05-06T09:00:00Z"
    assert returned["ashes_return_method"] == "collected_by_client"
    with pytest.raises(InvalidStateError, match="final"):
        move(store, care["id"], "completed", at="2026-05-07T09:00:00Z")
    assert get_body_care(store, care["id"])["status"] == "ashes_returned"
    assert [row["id"] for row in list_body_care(store, status="ashes_returned")] == [care["id"]]
    assert list_body_care(store, provider_name="Other") == []
    assert list_body_care(store, arrangement_type="burial") == []
    with pytest.raises(NotFoundError, match="body care arrangement 99"):
        get_body_care(store, 99)


def test_other_arrangement_lifecycles(store: Store, clinic: dict[str, int]) -> None:
    # Communal cremation completes after cremation; ashes never return.
    communal = arrange(
        store,
        death(store, clinic)["id"],
        arrangement_type="communal_cremation",
        fee=None,
    )
    assert communal["fee"] is None and communal["fee_cents"] is None
    move(store, communal["id"], "collected_by_provider", at="2026-05-02T09:00:00Z")
    move(store, communal["id"], "cremated", at="2026-05-03T09:00:00Z")
    with pytest.raises(InvalidStateError, match="cannot become ashes_returned"):
        move(store, communal["id"], "ashes_returned", at="2026-05-04T09:00:00Z")
    done = move(store, communal["id"], "completed", at="2026-05-04T09:00:00Z")
    assert done["completed_at"] == "2026-05-04T09:00:00Z" and done["ashes_returned_at"] is None

    # Client collection completes straight from arranged.
    second = create_second_animal(store, clinic)
    collected = arrange(
        store,
        death(store, clinic, animal_id=second["id"])["id"],
        arrangement_type="client_collection",
        provider_name=None,
    )
    with pytest.raises(InvalidStateError, match="cannot become collected_by_provider"):
        move(store, collected["id"], "collected_by_provider", at="2026-05-02T09:00:00Z")
    done = move(store, collected["id"], "completed", at="2026-05-01T12:00:00Z")
    assert done["collected_at"] is None and done["completed_at"] == "2026-05-01T12:00:00Z"

    # Burial may complete without provider collection; donation may not.
    third = create_second_animal(store, clinic)
    burial = arrange(
        store,
        death(store, clinic, animal_id=third["id"])["id"],
        arrangement_type="burial",
        provider_name=None,
    )
    assert move(store, burial["id"], "completed", at="2026-05-02T09:00:00Z")["status"] == (
        "completed"
    )


def test_arrangement_rules(store: Store, clinic: dict[str, int]) -> None:
    record = death(store, clinic)
    with pytest.raises(NotFoundError, match="euthanasia record 99"):
        arrange(store, 99)
    with pytest.raises(ValidationError, match="arrangement type"):
        arrange(store, record["id"], arrangement_type="sky_burial")
    with pytest.raises(ValidationError, match="cannot be arranged before the death"):
        arrange(store, record["id"], arranged_at="2026-05-01T09:00:00Z")
    with pytest.raises(ValidationError, match="keepsake description needs"):
        arrange(store, record["id"], keepsake_description="fur clipping")
    with pytest.raises(ValidationError, match="fee"):
        arrange(store, record["id"], fee="-1.00")
    with pytest.raises(ValidationError, match="at most"):
        arrange(store, record["id"], fee="100000.01")
    care = arrange(store, record["id"])
    with pytest.raises(InvalidStateError, match="cannot become arranged"):
        move(store, care["id"], "arranged")
    with pytest.raises(ValidationError, match="ashes return method"):
        move(store, care["id"], "collected_by_provider", ashes_return_method="carrier_pigeon")


def test_condolence_recording_and_due_list(store: Store, clinic: dict[str, int]) -> None:
    record = death(store, clinic)
    assert condolence_due(store, as_of="2026-05-07") == []
    due = condolence_due(store, as_of="2026-05-09")
    assert len(due) == 1 and set(due[0]) == set(CondolenceDue.__annotations__)
    assert due[0]["condolence_due_on"] == "2026-05-08" and due[0]["days_overdue"] == 1
    assert condolence_due(store, as_of="2026-05-03", within_days=2)[0]["days_overdue"] == 0
    with pytest.raises(ValidationError, match="within days"):
        condolence_due(store, within_days=91)
    with pytest.raises(ValidationError, match="cannot be sent before the death"):
        record_condolence(
            store,
            actor=ACTOR,
            euthanasia_record_id=record["id"],
            channel="post",
            sent_by=clinic["nurse_id"],
            sent_at="2026-05-01T09:00:00Z",
        )
    with pytest.raises(ValidationError, match="channel"):
        record_condolence(
            store,
            actor=ACTOR,
            euthanasia_record_id=record["id"],
            channel="telegram",
            sent_by=clinic["nurse_id"],
        )
    sent = record_condolence(
        store,
        actor=ACTOR,
        euthanasia_record_id=record["id"],
        channel="post",
        sent_by=clinic["nurse_id"],
        sent_at="2026-05-04T09:00:00Z",
        template_ref="card-v1",
    )
    assert set(sent) == set(Condolence.__annotations__)
    assert sent["owner_name"] == "Ada Lovelace" and sent["sent_by_name"] == "Alan Turing"
    # A second condolence (a call after the card) stays on record.
    record_condolence(
        store,
        actor=ACTOR,
        euthanasia_record_id=record["id"],
        channel="phone",
        sent_by=clinic["veterinarian_id"],
        sent_at="2026-05-05T09:00:00Z",
    )
    assert condolence_due(store, as_of="2026-06-01") == []
    listed = list_condolences(store, euthanasia_record_id=record["id"])
    assert [row["channel"] for row in listed] == ["post", "phone"]
    assert list_condolences(store, channel="email") == []
    assert len(list_condolences(store, owner_id=clinic["owner_id"])) == 2


def test_overdue_lists(store: Store, clinic: dict[str, int]) -> None:
    record = death(store, clinic)
    care = arrange(store, record["id"], fee="180.00")
    assert collection_overdue(store, as_of="2026-05-04") == []
    overdue = collection_overdue(store, as_of="2026-05-06")
    assert len(overdue) == 1 and set(overdue[0]) == set(OverdueBodyCare.__annotations__)
    assert overdue[0]["days_overdue"] == 2
    assert collection_overdue(store, as_of="2026-05-06", days=10) == []
    with pytest.raises(ValidationError, match="days"):
        collection_overdue(store, days=366)
    move(store, care["id"], "collected_by_provider", at="2026-05-06T09:00:00Z")
    assert collection_overdue(store, as_of="2026-05-20") == []
    move(store, care["id"], "cremated", at="2026-05-07T09:00:00Z")
    assert ashes_overdue(store, as_of="2026-05-21") == []
    ashes = ashes_overdue(store, as_of="2026-05-25")
    assert len(ashes) == 1 and ashes[0]["days_overdue"] == 4
    move(store, care["id"], "ashes_returned", at="2026-05-26T09:00:00Z")
    assert ashes_overdue(store, as_of="2026-06-30") == []


def test_branch_and_provider_summaries(store: Store, clinic: dict[str, int]) -> None:
    create_branch(store, actor=ACTOR, code="NORTH", name="Northgate", timezone="Europe/London")
    record = death(store, clinic)
    care = arrange(store, record["id"], fee="180.00")
    move(store, care["id"], "collected_by_provider", at="2026-05-02T09:00:00Z")
    move(store, care["id"], "cremated", at="2026-05-03T09:00:00Z")
    second = create_second_animal(store, clinic)
    other = death(
        store,
        clinic,
        animal_id=second["id"],
        performed_at="2026-06-01T10:00:00Z",
        consent_at="2026-06-01T09:00:00Z",
    )
    arrange(
        store,
        other["id"],
        arrangement_type="client_collection",
        provider_name=None,
        arranged_at="2026-06-01T11:00:00Z",
    )
    record_condolence(
        store,
        actor=ACTOR,
        euthanasia_record_id=record["id"],
        channel="email",
        sent_by=clinic["nurse_id"],
        sent_at="2026-05-04T09:00:00Z",
    )
    branches = branch_summary(store)
    assert set(branches[0]) == set(BranchEndOfLifeSummary.__annotations__)
    main, north = branches
    assert main["branch_code"] == "MAIN" and main["deaths"] == 2
    assert main["individual_cremations"] == 1 and main["client_collections"] == 1
    assert main["arrangements_open"] == 2 and main["ashes_awaiting_return"] == 1
    assert main["condolences_sent"] == 1 and main["deaths_without_condolence"] == 1
    assert main["body_care_fees_cents"] == 18000 and main["body_care_fees"] == "180.00"
    assert north["deaths"] == 0 and north["body_care_fees"] == "0.00"
    may = branch_summary(store, from_date="2026-05-01", to_date="2026-05-31")[0]
    assert may["deaths"] == 1 and may["condolences_sent"] == 1
    with pytest.raises(ValidationError, match="both --from and --to"):
        branch_summary(store, from_date="2026-05-01")

    providers = provider_summary(store)
    assert set(providers[0]) == set(ProviderSummary.__annotations__)
    assert providers[0]["provider_name"] == "Peaceful Paws"
    assert providers[0]["arrangements"] == 1 and providers[0]["cremated"] == 1
    assert providers[0]["individual_cremations"] == 1 and providers[0]["fees"] == "180.00"
    assert providers[1]["provider_name"] is None and providers[1]["arranged"] == 1
    june = provider_summary(store, from_date="2026-06-01", to_date="2026-06-30")
    assert len(june) == 1 and june[0]["provider_name"] is None


def test_cli_end_to_end(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    seed_cli_clinic(db)
    record = ok_json_as(
        db,
        ACTOR,
        capsys,
        "euthanasia",
        "record",
        "--animal-id",
        "1",
        "--attending-staff-id",
        "1",
        "--consent-reference",
        "CONSENT-1",
        "--consent-recorded-by",
        "1",
        "--consent-at",
        "2026-05-01T09:00:00Z",
        "--performed-at",
        "2026-05-01T10:00:00Z",
        "--reason-category",
        "quality_of_life",
        "--owner-present",
    )
    assert record["id"] == 1 and record["owner_present"] is True  # type: ignore[index]
    code, err = err_cli_as(
        db,
        ACTOR,
        capsys,
        "euthanasia",
        "record",
        "--animal-id",
        "1",
        "--attending-staff-id",
        "1",
        "--consent-reference",
        "CONSENT-2",
        "--consent-recorded-by",
        "1",
        "--consent-at",
        "2026-05-01T09:00:00Z",
        "--performed-at",
        "2026-05-01T10:00:00Z",
        "--reason-category",
        "quality_of_life",
    )
    assert code == 1 and "already has a euthanasia record" in err
    care = ok_json_as(
        db,
        ACTOR,
        capsys,
        "body-care",
        "arrange",
        "--record-id",
        "1",
        "--type",
        "individual_cremation",
        "--provider-name",
        "Peaceful Paws",
        "--arranged-at",
        "2026-05-01T11:00:00Z",
        "--paw-print",
        "--fee",
        "180.00",
    )
    assert care["fee"] == "180.00" and care["paw_print_requested"] is True  # type: ignore[index]
    ok_json_as(db, ACTOR, capsys, "body-care", "collect", "1", "--at", "2026-05-02T09:00:00Z")
    ok_json_as(db, ACTOR, capsys, "body-care", "cremate", "1", "--at", "2026-05-03T09:00:00Z")
    overdue = ok_json_as(db, ACTOR, capsys, "body-care", "ashes-overdue", "--as-of", "2026-05-25")
    assert overdue[0]["days_overdue"] == 8  # type: ignore[index]
    ok_json_as(
        db,
        ACTOR,
        capsys,
        "body-care",
        "return-ashes",
        "1",
        "--ashes-return-method",
        "posted",
        "--at",
        "2026-05-26T09:00:00Z",
    )
    due = ok_json_as(db, ACTOR, capsys, "condolence", "due", "--as-of", "2026-05-09")
    assert due[0]["days_overdue"] == 1  # type: ignore[index]
    ok_json_as(
        db,
        ACTOR,
        capsys,
        "condolence",
        "record",
        "--record-id",
        "1",
        "--channel",
        "post",
        "--sent-by",
        "1",
        "--sent-at",
        "2026-05-04T09:00:00Z",
    )
    listed = ok_json_as(db, ACTOR, capsys, "condolence", "list", "--record-id", "1")
    assert len(listed) == 1  # type: ignore[arg-type]
    shown = ok_json_as(db, ACTOR, capsys, "euthanasia", "show", "1")
    assert shown["animal_name"] == "Biscuit"  # type: ignore[index]
    care_shown = ok_json_as(db, ACTOR, capsys, "body-care", "show", "1")
    assert care_shown["status"] == "ashes_returned"  # type: ignore[index]
    branches = ok_json_as(db, ACTOR, capsys, "euthanasia", "branch-summary")
    assert branches[0]["deaths"] == 1  # type: ignore[index]
    providers = ok_json_as(db, ACTOR, capsys, "body-care", "provider-summary")
    assert providers[0]["provider_name"] == "Peaceful Paws"  # type: ignore[index]
    collection = ok_json_as(
        db, ACTOR, capsys, "body-care", "collection-overdue", "--as-of", "2026-06-01"
    )
    assert collection == []


def test_export_health_and_migration_34(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    record = death(store, clinic)
    arrange(store, record["id"])
    record_condolence(
        store,
        actor=ACTOR,
        euthanasia_record_id=record["id"],
        channel="email",
        sent_by=clinic["nurse_id"],
        sent_at="2026-05-04T09:00:00Z",
    )
    assert store.schema_version == 34
    health = health_report(store)
    assert health["status"] == "ok"
    assert health["counts"]["euthanasia_records"] == 1
    assert health["counts"]["body_care_arrangements"] == 1
    assert health["counts"]["condolence_communications"] == 1
    assert_export_only(
        store,
        tmp_path,
        ("euthanasia_records", "body_care_arrangements", "condolence_communications"),
    )
    path = tmp_path / "old.db"
    seed_legacy_owner(database_at_schema(path, 33))
    with Store(path) as upgraded:
        assert upgraded.schema_version == 34
        assert {
            "euthanasia_records",
            "body_care_arrangements",
            "condolence_communications",
        } <= table_names(upgraded)
        assert (
            upgraded.connection.execute("SELECT full_name FROM owners WHERE id = 1").fetchone()[0]
            == "Ada"
        )
