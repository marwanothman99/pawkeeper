"""Data-quality checks: registry duplicates/completeness and clinical.

Seeded through domain creators; corrupt states are written raw only
where the domain rightly refuses to express them, with the reason at
the call site. Every check gets a negative (clean) and positive
(finding) assertion at a fixed as-of instant.
"""

from __future__ import annotations

from pawkeeper.boarding import create_kennel
from pawkeeper.branches import create_branch
from pawkeeper.care_plans import complete_care_plan, create_care_plan
from pawkeeper.clinical import add_treatment, close_visit, set_treatment_status
from pawkeeper.insurance import create_insurer
from pawkeeper.inventory import create_medicine
from pawkeeper.lab import order_lab_test
from pawkeeper.prices import create_price_item
from pawkeeper.registry import create_animal, create_owner, create_room, create_staff
from pawkeeper.scheduling import change_status
from pawkeeper.store import Store
from pawkeeper.vaccinations import record_vaccination
from pawkeeper.waitlist import add_waitlist_entry
from tests.conftest import (
    ACTOR,
    book_clinic_appointment,
    insert_overlapping_appointment,
    open_clinic_visit,
    quality_findings,
    raw_sql,
    schedule_surgery_case,
)


def checked_visit(
    store: Store, clinic: dict[str, int], appointment_id: int, started_at: str
) -> dict[str, object]:
    change_status(store, actor=ACTOR, appointment_id=appointment_id, new_status="checked_in")
    return open_clinic_visit(store, clinic, appointment_id, started_at=started_at)


def test_owner_duplicate_phone_name_and_no_contact(store: Store) -> None:
    first = create_owner(
        store,
        actor=ACTOR,
        full_name="Sam Reyes",
        email="sam@example.com",
        phone="+1 (555) 010-2030",
    )
    assert quality_findings(store, "owner_duplicate_phone_name") == []
    second = create_owner(
        store,
        actor=ACTOR,
        full_name="sam reyes",
        email="sam2@example.com",
        phone="15550102030",
    )
    findings = quality_findings(store, "owner_duplicate_phone_name")
    assert [f["entity_id"] for f in findings] == [first["id"], second["id"]]
    assert all(f["severity"] == "warning" for f in findings)
    # Both have a phone, so neither is contact-less; a bare owner is.
    assert quality_findings(store, "owner_no_contact") == []
    bare = create_owner(store, actor=ACTOR, full_name="No Phone", email="np@example.com")
    findings = quality_findings(store, "owner_no_contact")
    assert [f["entity_id"] for f in findings] == [bare["id"]]
    assert findings[0]["severity"] == "info"


def test_animal_microchip_variant_and_duplicate_identity(
    store: Store, clinic: dict[str, int]
) -> None:
    create_animal(
        store,
        actor=ACTOR,
        owner_id=clinic["owner_id"],
        name="Pepper",
        species="dog",
        microchip="985-112 003",
        birth_date="2022-01-01",
    )
    assert quality_findings(store, "animal_microchip_variant") == []
    twin = create_animal(
        store,
        actor=ACTOR,
        owner_id=clinic["owner_id"],
        name="pepper",
        species="Dog",
        microchip="985112003",
        birth_date="2022-01-01",
    )
    chip = quality_findings(store, "animal_microchip_variant")
    assert len(chip) == 2 and twin["id"] in [f["entity_id"] for f in chip]
    identity = quality_findings(store, "animal_duplicate_identity")
    assert len(identity) == 2


def test_staff_email_variant_medicine_and_insurer_duplicates(
    store: Store, clinic: dict[str, int]
) -> None:
    assert quality_findings(store, "staff_duplicate_email_variant") == []
    # Domain lowercases emails, so a case variant can only arrive raw
    # (e.g. a hand-edited import); that is the state being detected.
    raw_sql(
        store, "UPDATE staff SET email = 'GRACE@example.com' WHERE id = ?", (clinic["nurse_id"],)
    )
    findings = quality_findings(store, "staff_duplicate_email_variant")
    assert len(findings) == 2
    assert all(f["branch_code"] == "MAIN" for f in findings)

    create_medicine(store, actor=ACTOR, sku="AMOX-250", name="Amoxicillin", unit="250mg tablet")
    assert quality_findings(store, "medicine_duplicate_name_unit") == []
    create_medicine(store, actor=ACTOR, sku="AMOX-250B", name="amoxicillin", unit="250MG TABLET")
    assert len(quality_findings(store, "medicine_duplicate_name_unit")) == 2

    create_insurer(store, actor=ACTOR, name="PetCover")
    assert quality_findings(store, "insurer_duplicate_name_variant") == []
    # Insurer names are unique exact-match; the case variant is raw-only.
    raw_sql(
        store,
        "INSERT INTO insurers (name, active, created_at) VALUES ('petcover', 1, ?)",
        ("2026-01-01T00:00:00Z",),
    )
    assert len(quality_findings(store, "insurer_duplicate_name_variant")) == 2


def test_animal_incomplete_record_detail(store: Store, clinic: dict[str, int]) -> None:
    findings = quality_findings(store, "animal_incomplete_record")
    assert [f["entity_id"] for f in findings] == [clinic["animal_id"]]
    assert findings[0]["detail"] == "missing: breed birth_date microchip"
    complete = create_animal(
        store,
        actor=ACTOR,
        owner_id=clinic["owner_id"],
        name="Full",
        species="cat",
        breed="tabby",
        birth_date="2021-05-01",
        microchip="123",
        weight_grams=4000,
    )
    ids = [f["entity_id"] for f in quality_findings(store, "animal_incomplete_record")]
    assert complete["id"] not in ids


def test_inactive_branch_facilities_and_same_name_rooms_legal(
    store: Store, clinic: dict[str, int]
) -> None:
    north = create_branch(store, actor=ACTOR, code="NORTH", name="North")
    # Same room/kennel names at another branch are legal, never flagged.
    create_room(store, actor=ACTOR, name="Consult 1", kind="consult", branch="NORTH")
    create_kennel(store, actor=ACTOR, name="Ward A", capacity=1)
    create_kennel(store, actor=ACTOR, name="Ward A", capacity=1, branch="NORTH")
    create_staff(
        store,
        actor=ACTOR,
        full_name="North Vet",
        role="veterinarian",
        email="north@example.com",
        branch="NORTH",
    )
    for code in (
        "staff_at_inactive_branch",
        "room_at_inactive_branch",
        "kennel_at_inactive_branch",
    ):
        assert quality_findings(store, code) == []
    # Domain refuses to deactivate a branch with staff/rooms/kennels,
    # so the stranded state is written raw, as a bad import could.
    raw_sql(store, "UPDATE branches SET status = 'inactive' WHERE id = ?", (north["id"],))
    assert len(quality_findings(store, "staff_at_inactive_branch")) == 1
    assert len(quality_findings(store, "room_at_inactive_branch")) == 1
    assert len(quality_findings(store, "kennel_at_inactive_branch")) == 1


def test_appointment_stale_states_and_overlap(store: Store, clinic: dict[str, int]) -> None:
    booked = book_clinic_appointment(store, clinic, starts_at="2026-05-01T10:00:00Z")
    findings = quality_findings(store, "appointment_booked_past")
    assert [f["entity_id"] for f in findings] == [booked["id"]]
    assert findings[0]["branch_code"] == "MAIN"
    change_status(store, actor=ACTOR, appointment_id=int(booked["id"]), new_status="checked_in")
    assert quality_findings(store, "appointment_booked_past") == []
    stale = quality_findings(store, "appointment_checked_in_stale")
    assert [f["entity_id"] for f in stale] == [booked["id"]]
    # Booking refuses overlaps, so a clashing row is raw-only corruption.
    assert quality_findings(store, "appointment_overlap") == []
    insert_overlapping_appointment(store, clinic)
    overlap = quality_findings(store, "appointment_overlap")
    assert len(overlap) == 1 and overlap[0]["severity"] == "error"
    assert "veterinarian" in str(overlap[0]["detail"])


def test_visit_treatment_and_link_mismatches(store: Store, clinic: dict[str, int]) -> None:
    appointment = book_clinic_appointment(store, clinic, starts_at="2026-01-05T10:00:00Z")
    visit = checked_visit(store, clinic, int(appointment["id"]), "2026-01-05T10:05:00Z")
    assert len(quality_findings(store, "visit_open_stale")) == 1
    treatment = add_treatment(
        store,
        actor=ACTOR,
        visit_id=int(visit["id"]),
        kind="procedure",
        description="dental scale",
    )
    planned = quality_findings(store, "treatment_planned_old")
    assert [f["entity_id"] for f in planned] == [treatment["id"]]
    # A dangling price code cannot be added through the domain (it
    # validates the price list), so it is written raw.
    assert quality_findings(store, "treatment_dangling_price_code") == []
    raw_sql(store, "UPDATE treatments SET price_code = 'GONE' WHERE id = ?", (treatment["id"],))
    assert len(quality_findings(store, "treatment_dangling_price_code")) == 1
    set_treatment_status(store, actor=ACTOR, treatment_id=int(treatment["id"]), status="cancelled")
    close_visit(store, actor=ACTOR, visit_id=int(visit["id"]), ended_at="2026-01-05T11:00:00Z")
    assert quality_findings(store, "visit_open_stale") == []
    # Visit/appointment animal disagreement is refused at open; raw only.
    assert quality_findings(store, "visit_appointment_mismatch") == []
    other = create_animal(
        store, actor=ACTOR, owner_id=clinic["owner_id"], name="Other", species="cat"
    )
    raw_sql(store, "UPDATE visits SET animal_id = ? WHERE id = ?", (other["id"], visit["id"]))
    assert len(quality_findings(store, "visit_appointment_mismatch")) == 1


def test_lab_and_surgery_stale_and_mismatch(
    store: Store, clinic: dict[str, int], theatre: dict[str, int]
) -> None:
    order = order_lab_test(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        test_name="CBC",
        sample_type="blood",
        ordered_by=clinic["veterinarian_id"],
        ordered_at="2026-05-01T09:00:00Z",
    )
    stale = quality_findings(store, "lab_order_stale")
    assert [f["entity_id"] for f in stale] == [order["id"]]
    assert quality_findings(store, "lab_order_visit_mismatch") == []
    appointment = book_clinic_appointment(store, clinic, starts_at="2026-05-02T10:00:00Z")
    visit = checked_visit(store, clinic, int(appointment["id"]), "2026-05-02T10:05:00Z")
    # Linking an order to another animal's visit is refused; raw only.
    other = create_animal(
        store, actor=ACTOR, owner_id=clinic["owner_id"], name="Other", species="cat"
    )
    raw_sql(
        store,
        "UPDATE lab_orders SET animal_id = ?, visit_id = ? WHERE id = ?",
        (other["id"], visit["id"], order["id"]),
    )
    assert len(quality_findings(store, "lab_order_visit_mismatch")) == 1

    case = schedule_surgery_case(store, theatre, starts_at="2026-05-03T09:00:00Z")
    scheduled = quality_findings(store, "surgery_scheduled_past")
    assert [f["entity_id"] for f in scheduled] == [case["id"]]
    assert quality_findings(store, "surgery_case_stale_active") == []
    # Lifecycle transitions are gated; a stuck admitted case is raw.
    raw_sql(store, "UPDATE surgery_cases SET status = 'admitted' WHERE id = ?", (case["id"],))
    assert quality_findings(store, "surgery_scheduled_past") == []
    assert len(quality_findings(store, "surgery_case_stale_active")) == 1
    # Follow-up for another animal cannot be set through the domain.
    assert quality_findings(store, "surgery_follow_up_mismatch") == []
    follow = book_clinic_appointment(store, clinic, starts_at="2026-05-20T10:00:00Z")
    raw_sql(
        store, "UPDATE appointments SET animal_id = ? WHERE id = ?", (other["id"], follow["id"])
    )
    raw_sql(
        store,
        "UPDATE surgery_cases SET follow_up_appointment_id = ? WHERE id = ?",
        (follow["id"], case["id"]),
    )
    assert len(quality_findings(store, "surgery_follow_up_mismatch")) == 1


def test_care_plan_overdue_event_mismatch_weight_and_vaccination(
    store: Store, clinic: dict[str, int]
) -> None:
    plan = create_care_plan(
        store,
        actor=ACTOR,
        name="Annual check",
        kind="checkup",
        interval_days=365,
        starts_on="2026-01-01",
        animal_id=clinic["animal_id"],
    )
    overdue = quality_findings(store, "care_plan_overdue")
    assert [f["entity_id"] for f in overdue] == [plan["id"]]
    complete_care_plan(store, actor=ACTOR, plan_id=int(plan["id"]), completed_on="2026-05-30")
    assert quality_findings(store, "care_plan_overdue") == []
    # An event linked to another animal's visit is raw-only corruption.
    assert quality_findings(store, "care_plan_event_link_mismatch") == []
    other = create_animal(
        store, actor=ACTOR, owner_id=clinic["owner_id"], name="Other", species="cat"
    )
    appointment = book_clinic_appointment(store, clinic, starts_at="2026-05-02T10:00:00Z")
    visit = checked_visit(store, clinic, int(appointment["id"]), "2026-05-02T10:05:00Z")
    raw_sql(store, "UPDATE visits SET animal_id = ? WHERE id = ?", (other["id"], visit["id"]))
    raw_sql(store, "UPDATE care_plan_events SET visit_id = ?", (visit["id"],))
    assert len(quality_findings(store, "care_plan_event_link_mismatch")) == 1

    # Weight recorded at registration (created now) is fresh; ageing
    # the animal row raw simulates a year without a weigh-in.
    assert quality_findings(store, "animal_weight_stale") == []
    raw_sql(
        store,
        "UPDATE animals SET created_at = '2024-01-01T00:00:00Z' WHERE id = ?",
        (clinic["animal_id"],),
    )
    stale = quality_findings(store, "animal_weight_stale")
    assert [f["entity_id"] for f in stale] == [clinic["animal_id"]]

    record_vaccination(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        vaccine="rabies",
        administered_on="2025-01-01",
        interval_days=365,
        administered_by=clinic["veterinarian_id"],
    )
    overdue_vax = quality_findings(store, "vaccination_overdue")
    assert len(overdue_vax) == 1 and "rabies" in str(overdue_vax[0]["detail"])
    # A booster supersedes the old dose: latest-dose rule, no finding.
    record_vaccination(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        vaccine="rabies",
        administered_on="2026-05-01",
        interval_days=365,
        administered_by=clinic["veterinarian_id"],
    )
    assert quality_findings(store, "vaccination_overdue") == []


def test_waitlist_link_mismatch(store: Store, clinic: dict[str, int]) -> None:
    entry = add_waitlist_entry(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        earliest_at="2026-06-02T09:00:00Z",
        latest_at="2026-06-02T17:00:00Z",
        reason="checkup",
    )
    assert quality_findings(store, "waitlist_link_mismatch") == []
    # Promotion books through the domain; a booked entry with no
    # appointment link can only be written raw.
    raw_sql(store, "UPDATE waitlist_entries SET status = 'booked' WHERE id = ?", (entry["id"],))
    findings = quality_findings(store, "waitlist_link_mismatch")
    assert [f["entity_id"] for f in findings] == [entry["id"]]
    assert findings[0]["severity"] == "error"


def test_price_item_seed_is_not_a_finding(store: Store) -> None:
    create_price_item(store, actor=ACTOR, code="CONSULT", name="Consult", unit_price="45.00")
    assert quality_findings(store, "treatment_dangling_price_code") == []


def test_check_table_row_kinds() -> None:
    """Each row encoding builds the spec its builder would have."""
    from pawkeeper.quality_types import check_table

    def probe(store: object, context: object) -> list[object]:
        return []

    checks = check_table(
        (
            (
                "a",
                "error",
                "thing",
                "branch",
                "SELECT id FROM t WHERE x = 1",
                "t.branch_id",
                "t.id",
                False,
            ),
            ("b", "warning", "thing", "unscoped", "SELECT id FROM t", None, "id", True),
            (
                "c",
                "info",
                "thing",
                "direct scoped",
                "SELECT id FROM t ORDER BY id",
                "",
                None,
                False,
            ),
            (
                "d",
                "info",
                "thing",
                "direct unscoped",
                "SELECT id FROM t ORDER BY id",
                None,
                None,
                False,
            ),
            ("e", "error", "thing", "probe", None, "", None, False, probe),  # type: ignore[arg-type]
        )
    )
    assert [check.branch_scoped for check in checks] == [True, False, True, False, True]
    assert "t.branch_id = :branch_id" in (checks[0].sql or "")
    assert ":branch_id IS NULL" in (checks[1].sql or "") and checks[1].repairable
    assert checks[2].sql == "SELECT id FROM t ORDER BY id"
    assert checks[4].probe is probe and checks[4].sql is None
