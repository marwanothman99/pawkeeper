"""Data-quality checks: boarding, rota, reminders, and safe repairs."""

from __future__ import annotations

import pytest
from tests.conftest import ACTOR, QUALITY_AS_OF, book_clinic_appointment, quality_findings
from tests.test_insurance import make_policy

from vetora.boarding import create_kennel, reserve_stay
from vetora.errors import ValidationError
from vetora.quality_repairs import repair_quality
from vetora.registry import create_animal
from vetora.reminders import generate_reminders, list_reminders
from vetora.rota import publish_week
from vetora.rota_shifts import create_shift
from vetora.store import Store
from vetora.waitlist import add_waitlist_entry


def raw(store: Store, sql: str, params: tuple[object, ...] = ()) -> None:
    store.connection.execute(sql, params)


def test_boarding_past_checkout_and_over_capacity(store: Store, clinic: dict[str, int]) -> None:
    kennel = create_kennel(store, actor=ACTOR, name="Ward A", capacity=1)
    stay = reserve_stay(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        kennel_id=int(kennel["id"]),
        starts_at="2026-05-28T09:00:00Z",
        ends_at="2026-05-30T09:00:00Z",
    )
    findings = quality_findings(store, "boarding_past_checkout_active")
    assert [f["entity_id"] for f in findings] == [stay["id"]]
    assert quality_findings(store, "boarding_kennel_over_capacity") == []
    other = create_animal(
        store, actor=ACTOR, owner_id=clinic["owner_id"], name="Other", species="cat"
    )
    # Capacity is enforced at reservation; an over-capacity overlap
    # can only be written raw.
    raw(
        store,
        "INSERT INTO boarding_stays (animal_id, kennel_id, starts_at, ends_at,"
        " status, created_at) VALUES (?, ?, ?, ?, 'checked_in', ?)",
        (
            other["id"],
            kennel["id"],
            "2026-05-29T09:00:00Z",
            "2026-05-31T09:00:00Z",
            "2026-05-29T09:00:00Z",
        ),
    )
    over = quality_findings(store, "boarding_kennel_over_capacity")
    assert len(over) == 2 and all(f["severity"] == "error" for f in over)


def test_rota_published_past_and_shift_overlap(store: Store, clinic: dict[str, int]) -> None:
    shift = create_shift(
        store,
        actor=ACTOR,
        staff_id=clinic["veterinarian_id"],
        starts_at="2026-05-25T08:00:00Z",
        ends_at="2026-05-25T16:00:00Z",
    )
    assert quality_findings(store, "rota_shift_published_past") == []
    publish_week(store, actor=ACTOR, branch=None, week_start="2026-05-25")
    findings = quality_findings(store, "rota_shift_published_past")
    assert [f["entity_id"] for f in findings] == [shift["id"]]
    assert findings[0]["severity"] == "info"
    assert quality_findings(store, "shift_overlap_same_staff") == []
    # Overlapping shifts are refused at creation; raw only.
    week_id = store.connection.execute(
        "SELECT rota_week_id FROM shifts WHERE id = ?", (shift["id"],)
    ).fetchone()[0]
    raw(
        store,
        "INSERT INTO shifts (rota_week_id, branch_id, staff_id, role_on_shift,"
        " starts_at, ends_at, status, created_by, created_at)"
        " VALUES (?, 1, ?, 'veterinarian', ?, ?, 'published', 'import', ?)",
        (
            week_id,
            clinic["veterinarian_id"],
            "2026-05-25T12:00:00Z",
            "2026-05-25T20:00:00Z",
            "2026-05-25T12:00:00Z",
        ),
    )
    overlap = quality_findings(store, "shift_overlap_same_staff")
    assert len(overlap) == 1 and overlap[0]["severity"] == "error"


def test_reminder_overdue_and_entity_missing(store: Store, clinic: dict[str, int]) -> None:
    book_clinic_appointment(store, clinic, starts_at="2026-05-30T10:00:00Z")
    generate_reminders(store, actor=ACTOR, on_date="2026-05-29", within_days=7)
    assert list_reminders(store, status="pending")
    overdue = quality_findings(store, "reminder_overdue_unsent")
    assert len(overdue) == 1
    assert quality_findings(store, "reminder_entity_missing") == []
    # The polymorphic entity reference has no FK; a reminder naming a
    # deleted appointment is exactly what this check exists to catch.
    raw(
        store,
        "INSERT INTO reminders (kind, entity, entity_id, owner_id, due_at, message,"
        " dedupe_key, status, created_at) VALUES ('appointment', 'appointment', 9999,"
        " ?, '2026-06-02T09:00:00Z', 'gone', 'appointment:9999', 'pending', ?)",
        (clinic["owner_id"], "2026-05-29T09:00:00Z"),
    )
    missing = quality_findings(store, "reminder_entity_missing")
    assert len(missing) == 1 and "9999" in str(missing[0]["detail"])


def test_waitlist_waiting_past_window(store: Store, clinic: dict[str, int]) -> None:
    entry = add_waitlist_entry(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        earliest_at="2026-05-20T09:00:00Z",
        latest_at="2026-05-20T17:00:00Z",
        reason="checkup",
        room_id=clinic["room_id"],
    )
    findings = quality_findings(store, "waitlist_waiting_past_window")
    assert [f["entity_id"] for f in findings] == [entry["id"]]
    assert findings[0]["branch_code"] == "MAIN"


def test_repair_policy_dry_run_then_apply_audited(store: Store, clinic: dict[str, int]) -> None:
    policy = make_policy(store, clinic, starts_on="2025-01-01", ends_on="2025-12-31")
    policy_id = int(policy["policy"]["id"])  # type: ignore[index]
    dry = repair_quality(
        store, actor="manager", check="policy_active_past_end", as_of=QUALITY_AS_OF
    )
    assert dry["dry_run"] is True and dry["candidate_count"] == 1 and dry["repaired"] == 0
    status = store.connection.execute(
        "SELECT status FROM policies WHERE id = ?", (policy_id,)
    ).fetchone()[0]
    assert status == "active"
    applied = repair_quality(
        store,
        actor="manager",
        check="policy_active_past_end",
        apply=True,
        as_of=QUALITY_AS_OF,
    )
    assert applied["repaired"] == 1
    row = store.connection.execute(
        "SELECT status, status_reason FROM policies WHERE id = ?", (policy_id,)
    ).fetchone()
    assert row[0] == "lapsed" and "quality repair" in row[1]
    audit = store.connection.execute(
        "SELECT actor, action FROM audit_log WHERE entity = 'policy'"
        " AND action = 'quality_repair_lapse'"
    ).fetchall()
    assert [(r[0], r[1]) for r in audit] == [("manager", "quality_repair_lapse")]
    assert quality_findings(store, "policy_active_past_end") == []
    # Idempotent: a second apply finds nothing left to repair.
    again = repair_quality(
        store,
        actor="manager",
        check="policy_active_past_end",
        apply=True,
        as_of=QUALITY_AS_OF,
    )
    assert again["repaired"] == 0


def test_repair_reminder_and_waitlist_apply(store: Store, clinic: dict[str, int]) -> None:
    book_clinic_appointment(store, clinic, starts_at="2026-05-30T10:00:00Z")
    generate_reminders(store, actor=ACTOR, on_date="2026-05-29", within_days=7)
    entry = add_waitlist_entry(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        earliest_at="2026-05-20T09:00:00Z",
        latest_at="2026-05-20T17:00:00Z",
        reason="checkup",
        room_id=clinic["room_id"],
    )
    dry = repair_quality(
        store, actor="manager", check="reminder_overdue_unsent", as_of=QUALITY_AS_OF
    )
    assert dry["candidate_count"] == 1
    assert list_reminders(store, status="pending")
    applied = repair_quality(
        store,
        actor="manager",
        check="reminder_overdue_unsent",
        apply=True,
        as_of=QUALITY_AS_OF,
    )
    assert applied["repaired"] == 1
    assert list_reminders(store, status="pending") == []
    assert len(list_reminders(store, status="cancelled")) == 1

    applied = repair_quality(
        store,
        actor="manager",
        check="waitlist_waiting_past_window",
        apply=True,
        as_of=QUALITY_AS_OF,
        branch="MAIN",
    )
    assert applied["repaired"] == 1
    status = store.connection.execute(
        "SELECT status FROM waitlist_entries WHERE id = ?", (entry["id"],)
    ).fetchone()[0]
    assert status == "expired"
    actions = store.connection.execute(
        "SELECT action FROM audit_log WHERE action LIKE 'quality_repair%' ORDER BY id"
    ).fetchall()
    assert [r[0] for r in actions] == ["quality_repair_expire", "quality_repair_expire"]


def test_repair_refusals_are_typed(store: Store, clinic: dict[str, int]) -> None:
    with pytest.raises(ValidationError, match="no safe automatic repair"):
        repair_quality(store, actor="manager", check="appointment_booked_past")
    with pytest.raises(ValidationError, match="unknown quality check"):
        repair_quality(store, actor="manager", check="nope")
    with pytest.raises(ValidationError, match="not branch-scoped"):
        repair_quality(store, actor="manager", check="policy_active_past_end", branch="MAIN")
    with pytest.raises(ValidationError, match="actor"):
        repair_quality(store, actor="  ", check="policy_active_past_end", apply=True)
