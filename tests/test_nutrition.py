"""Nutrition plans, weight entries, progress and reviews."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from conftest import ACTOR, ok_cli_as, ok_json_as, run_cli_as
from vetora.clinical import open_visit
from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from vetora.health import health_report
from vetora.nutrition import (
    change_nutrition_plan_status,
    create_nutrition_plan,
    get_nutrition_plan,
    list_nutrition_plans,
)
from vetora.nutrition_progress import (
    list_plan_reviews,
    overdue_reviews,
    plan_progress,
    review_nutrition_plan,
)
from vetora.nutrition_weights import list_weight_entries, record_weight
from vetora.registry import create_animal, create_staff, get_animal
from vetora.store import Store
from vetora.transfer import export_entity
from vetora.transfer_import import import_entity


def make_plan(store: Store, clinic: dict[str, int], **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "animal_id": clinic["animal_id"],
        "veterinarian_id": clinic["veterinarian_id"],
        "goal": "lose",
        "start_weight_grams": 10000,
        "target_weight_grams": 8000,
        "daily_kcal": 400,
        "food_name": "Weight control",
        "grams_per_day": 120,
        "starts_on": "2026-01-01",
        "review_on": "2026-01-15",
    }
    values.update(overrides)
    return create_nutrition_plan(store, **values)


def weigh(
    store: Store,
    clinic: dict[str, int],
    recorded_on: str,
    weight_grams: int,
    **overrides: Any,
) -> dict[str, Any]:
    return record_weight(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        recorded_on=recorded_on,
        weight_grams=weight_grams,
        **overrides,
    )


@pytest.mark.parametrize(
    ("goal", "target"),
    [
        ("lose", 10000),
        ("lose", 11000),
        ("gain", 10000),
        ("gain", 9000),
        ("maintain", 10201),
        ("maintain", 9799),
    ],
)
def test_goal_direction_must_match_target(
    store: Store, clinic: dict[str, int], goal: str, target: int
) -> None:
    with pytest.raises(ValidationError, match="plan needs a target"):
        make_plan(store, clinic, goal=goal, target_weight_grams=target)


def test_plan_validation_and_veterinarian_rules(store: Store, clinic: dict[str, int]) -> None:
    plan = make_plan(store, clinic, goal="maintain", target_weight_grams=10200)
    assert plan["status"] == "active" and plan["animal_name"] == "Biscuit"
    assert plan["veterinarian_name"] == "Grace Hopper" and plan["closed_by"] is None
    for overrides in (
        {"daily_kcal": 0},
        {"daily_kcal": 50001},
        {"grams_per_day": 0},
        {"start_weight_grams": 5, "target_weight_grams": 4},
        {"food_name": "  "},
        {"review_on": "2025-12-31"},
        {"goal": "shrink"},
    ):
        with pytest.raises(ValidationError):
            make_plan(store, clinic, **overrides)
    with pytest.raises(ValidationError, match="not a veterinarian"):
        make_plan(store, clinic, veterinarian_id=clinic["nurse_id"])
    inactive = create_staff(
        store,
        actor=ACTOR,
        full_name="Retired Vet",
        role="veterinarian",
        email="retired@example.com",
        active=False,
    )
    with pytest.raises(InvalidStateError, match="inactive"):
        make_plan(store, clinic, veterinarian_id=inactive["id"])
    with pytest.raises(NotFoundError, match="animal 999"):
        make_plan(store, clinic, animal_id=999)
    with pytest.raises(ValidationError, match="actor"):
        make_plan(store, clinic, actor=" ")


def test_one_active_plan_and_resume_conflict(store: Store, clinic: dict[str, int]) -> None:
    first = make_plan(store, clinic)
    with pytest.raises(ConflictError, match="already has an active"):
        make_plan(store, clinic)
    change_nutrition_plan_status(store, actor=ACTOR, plan_id=first["id"], new_status="paused")
    second = make_plan(store, clinic, starts_on="2026-02-01", review_on="2026-02-15")
    with pytest.raises(ConflictError, match="already has an active"):
        change_nutrition_plan_status(store, actor=ACTOR, plan_id=first["id"], new_status="active")
    assert get_nutrition_plan(store, first["id"])["status"] == "paused"
    change_nutrition_plan_status(
        store, actor=ACTOR, plan_id=second["id"], new_status="cancelled", reason="owner declined"
    )
    resumed = change_nutrition_plan_status(
        store, actor=ACTOR, plan_id=first["id"], new_status="active"
    )
    assert resumed["status"] == "active" and resumed["closed_reason"] is None
    closed = get_nutrition_plan(store, second["id"])
    assert closed["closed_by"] == ACTOR and closed["closed_reason"] == "owner declined"
    assert closed["closed_at"] is not None
    with pytest.raises(InvalidStateError, match="cannot become"):
        change_nutrition_plan_status(store, actor=ACTOR, plan_id=second["id"], new_status="active")
    assert [p["id"] for p in list_nutrition_plans(store, status="active")] == [first["id"]]
    assert len(list_nutrition_plans(store, animal_id=clinic["animal_id"], goal="lose")) == 2
    with pytest.raises(ValidationError):
        list_nutrition_plans(store, status="sleeping")
    with pytest.raises(NotFoundError, match="nutrition plan 999"):
        get_nutrition_plan(store, 999)


def test_weight_entries_supersede_and_headline_weight(store: Store, clinic: dict[str, int]) -> None:
    plan = make_plan(store, clinic)
    first = weigh(store, clinic, "2026-01-01", 10100, body_condition_score=7)
    assert first["plan_id"] == plan["id"] and first["recorded_by"] == ACTOR
    weigh(store, clinic, "2026-01-01", 10000, body_condition_score=7)
    weigh(store, clinic, "2026-01-15", 9300)
    entries = list_weight_entries(store, plan_id=plan["id"])
    assert [e["weight_grams"] for e in entries] == [10100, 10000, 9300]
    progress = plan_progress(store, plan_id=plan["id"], as_of="2026-01-15")
    assert progress["entries"] == 2 and progress["latest_weight_grams"] == 9300
    assert get_animal(store, clinic["animal_id"])["weight_grams"] == 9300
    weigh(store, clinic, "2026-01-08", 9700)  # backdated: history, not headline
    assert get_animal(store, clinic["animal_id"])["weight_grams"] == 9300


def test_weight_entry_validation(store: Store, clinic: dict[str, int]) -> None:
    plan = make_plan(store, clinic)
    other = create_animal(
        store, actor=ACTOR, owner_id=clinic["owner_id"], name="Miso", species="cat"
    )
    standalone = record_weight(
        store,
        actor=ACTOR,
        animal_id=other["id"],
        recorded_on="2026-01-02",
        weight_grams=4000,
        source="service",
    )
    assert standalone["plan_id"] is None
    cases: list[dict[str, Any]] = [
        {"recorded_on": "2999-01-01", "weight_grams": 9000},
        {"recorded_on": "2026-01-02", "weight_grams": 5},
        {"recorded_on": "2026-01-02", "weight_grams": 9000, "body_condition_score": 0},
        {"recorded_on": "2026-01-02", "weight_grams": 9000, "body_condition_score": 10},
        {"recorded_on": "2026-01-02", "weight_grams": 9000, "source": "visit"},
        {"recorded_on": "2026-01-02", "weight_grams": 9000, "visit_id": 1},
        {"recorded_on": "2025-12-31", "weight_grams": 9000, "plan_id": plan["id"]},
        {"recorded_on": "2026-01-02", "weight_grams": 9000, "source": "guessed"},
    ]
    for case in cases:
        with pytest.raises(ValidationError):
            weigh(store, clinic, **case)
    with pytest.raises(ValidationError, match="different animal"):
        record_weight(
            store,
            actor=ACTOR,
            animal_id=other["id"],
            recorded_on="2026-01-02",
            weight_grams=4000,
            plan_id=plan["id"],
        )
    visit = open_visit(
        store,
        actor=ACTOR,
        animal_id=clinic["animal_id"],
        veterinarian_id=clinic["veterinarian_id"],
        started_at="2026-01-03T10:00:00Z",
        presenting_complaint="weight check",
    )
    entry = weigh(store, clinic, "2026-01-03", 9900, source="visit", visit_id=visit["id"])
    assert entry["visit_id"] == visit["id"]
    with pytest.raises(ValidationError, match="different animal"):
        record_weight(
            store,
            actor=ACTOR,
            animal_id=other["id"],
            recorded_on="2026-01-03",
            weight_grams=4000,
            source="visit",
            visit_id=visit["id"],
        )
    with pytest.raises(NotFoundError, match="visit 999"):
        weigh(store, clinic, "2026-01-03", 9900, source="visit", visit_id=999)
    change_nutrition_plan_status(store, actor=ACTOR, plan_id=plan["id"], new_status="cancelled")
    with pytest.raises(InvalidStateError, match="closed"):
        weigh(store, clinic, "2026-01-04", 9800, plan_id=plan["id"])
    assert list_weight_entries(store, animal_id=other["id"])[0]["source"] == "service"


def test_progress_math_exact(store: Store, clinic: dict[str, int]) -> None:
    plan = make_plan(store, clinic)
    empty = plan_progress(store, plan_id=plan["id"], as_of="2026-01-10")
    assert empty["entries"] == 0 and empty["latest_weight_grams"] == 10000
    assert empty["percent_of_goal"] == 0.0 and empty["weekly_rate_grams"] is None
    assert empty["projected_target_on"] is None and empty["target_reached"] is False
    assert empty["review_overdue"] is False
    weigh(store, clinic, "2026-01-01", 10000)
    weigh(store, clinic, "2026-01-15", 9300)
    progress = plan_progress(store, plan_id=plan["id"], as_of="2026-01-20")
    assert progress["change_grams"] == -700 and progress["remaining_grams"] == 1300
    assert progress["percent_of_goal"] == 35.0
    assert progress["weekly_rate_grams"] == -350.0
    # 1300g at 50g/day from 15 January lands on 10 February.
    assert progress["projected_target_on"] == "2026-02-10"
    assert progress["review_overdue"] is True
    weigh(store, clinic, "2026-01-29", 7900)
    overshot = plan_progress(store, plan_id=plan["id"], as_of="2026-01-29")
    assert overshot["percent_of_goal"] == 105.0 and overshot["remaining_grams"] == -100
    assert overshot["target_reached"] is True
    assert overshot["projected_target_on"] == "2026-01-29"


def test_progress_gain_maintain_and_wrong_direction(store: Store, clinic: dict[str, int]) -> None:
    gain = make_plan(store, clinic, goal="gain", start_weight_grams=4000, target_weight_grams=5000)
    weigh(store, clinic, "2026-01-01", 4000)
    weigh(store, clinic, "2026-01-08", 3900)  # wrong direction: no projection
    progress = plan_progress(store, plan_id=gain["id"], as_of="2026-01-08")
    assert progress["percent_of_goal"] == -10.0 and progress["weekly_rate_grams"] == -100.0
    assert progress["projected_target_on"] is None
    weigh(store, clinic, "2026-01-15", 4500)
    progress = plan_progress(store, plan_id=gain["id"], as_of="2026-01-15")
    assert progress["percent_of_goal"] == 50.0 and progress["remaining_grams"] == 500
    assert progress["projected_target_on"] == "2026-01-29"
    change_nutrition_plan_status(store, actor=ACTOR, plan_id=gain["id"], new_status="cancelled")
    maintain = make_plan(
        store,
        clinic,
        goal="maintain",
        start_weight_grams=4500,
        target_weight_grams=4500,
        starts_on="2026-02-01",
        review_on="2026-03-01",
    )
    weigh(store, clinic, "2026-02-01", 4580)
    progress = plan_progress(store, plan_id=maintain["id"], as_of="2026-02-01")
    assert progress["percent_of_goal"] is None and progress["target_reached"] is True
    assert progress["projected_target_on"] == "2026-02-01"


def test_achieved_gating(store: Store, clinic: dict[str, int]) -> None:
    plan = make_plan(store, clinic)
    with pytest.raises(InvalidStateError, match="no recorded weights"):
        change_nutrition_plan_status(store, actor=ACTOR, plan_id=plan["id"], new_status="achieved")
    weigh(store, clinic, "2026-01-15", 8100)
    with pytest.raises(InvalidStateError, match="has not reached"):
        change_nutrition_plan_status(store, actor=ACTOR, plan_id=plan["id"], new_status="achieved")
    weigh(store, clinic, "2026-01-29", 8000)
    achieved = change_nutrition_plan_status(
        store, actor=ACTOR, plan_id=plan["id"], new_status="achieved", reason="target met"
    )
    assert achieved["status"] == "achieved" and achieved["closed_reason"] == "target met"
    with pytest.raises(InvalidStateError, match="final"):
        change_nutrition_plan_status(store, actor=ACTOR, plan_id=plan["id"], new_status="paused")


def review(store: Store, clinic: dict[str, int], plan_id: int, **overrides: Any) -> Any:
    values: dict[str, Any] = {
        "actor": ACTOR,
        "plan_id": plan_id,
        "reviewer_id": clinic["veterinarian_id"],
        "reviewed_on": "2026-01-15",
        "decision": "continue",
    }
    values.update(overrides)
    return review_nutrition_plan(store, **values)


def test_reviews_adjust_pause_and_achieve(store: Store, clinic: dict[str, int]) -> None:
    plan = make_plan(store, clinic)
    weigh(store, clinic, "2026-01-01", 10000)
    with pytest.raises(ValidationError, match="needs a new daily kcal"):
        review(store, clinic, plan["id"], decision="adjust")
    with pytest.raises(ValidationError, match="must differ"):
        review(store, clinic, plan["id"], decision="adjust", new_daily_kcal=400)
    with pytest.raises(ValidationError, match="only applies"):
        review(store, clinic, plan["id"], new_daily_kcal=350)
    with pytest.raises(InvalidStateError, match="cannot be achieved"):
        review(store, clinic, plan["id"], decision="achieve")
    adjusted = review(
        store,
        clinic,
        plan["id"],
        decision="adjust",
        new_daily_kcal=350,
        next_review_on="2026-02-15",
        notes="losing slowly",
    )
    assert adjusted["plan"]["daily_kcal"] == 350
    assert adjusted["plan"]["review_on"] == "2026-02-15"
    assert adjusted["review"]["reviewer_name"] == "Grace Hopper"
    with pytest.raises(ValidationError, match="previous review"):
        review(store, clinic, plan["id"], reviewed_on="2026-01-14")
    paused = review(store, clinic, plan["id"], reviewed_on="2026-02-15", decision="pause")
    assert paused["plan"]["status"] == "paused"
    with pytest.raises(InvalidStateError, match="only active plans are reviewed"):
        review(store, clinic, plan["id"], reviewed_on="2026-02-16")
    change_nutrition_plan_status(store, actor=ACTOR, plan_id=plan["id"], new_status="active")
    weigh(store, clinic, "2026-03-01", 7950)
    achieved = review(
        store,
        clinic,
        plan["id"],
        reviewed_on="2026-03-01",
        decision="achieve",
        notes="target met",
    )
    assert achieved["plan"]["status"] == "achieved"
    assert achieved["plan"]["closed_reason"] == "target met"
    assert [r["decision"] for r in list_plan_reviews(store, plan_id=plan["id"])] == [
        "adjust",
        "pause",
        "achieve",
    ]
    audit = store.connection.execute(
        "SELECT action FROM audit_log WHERE entity = 'nutrition_plan' ORDER BY id"
    ).fetchall()
    assert [row[0] for row in audit] == [
        "create",
        "review",
        "review",
        "status",
        "status",
        "review",
        "status",
    ]


def test_review_validation(store: Store, clinic: dict[str, int]) -> None:
    plan = make_plan(store, clinic)
    cases: list[dict[str, Any]] = [
        {"reviewed_on": "2999-01-01"},
        {"reviewed_on": "2025-12-31"},
        {"decision": "shrug"},
        {"next_review_on": "2026-01-14"},
        {"reviewer_id": clinic["nurse_id"]},
        {"decision": "adjust", "new_daily_kcal": 0},
    ]
    for case in cases:
        with pytest.raises((ValidationError, InvalidStateError)):
            review(store, clinic, plan["id"], **case)
    continued = review(store, clinic, plan["id"], next_review_on="2026-02-01")
    assert continued["plan"]["status"] == "active"
    assert continued["plan"]["review_on"] == "2026-02-01"
    assert continued["plan"]["daily_kcal"] == 400


def test_overdue_reviews(store: Store, clinic: dict[str, int]) -> None:
    plan = make_plan(store, clinic)
    other = create_animal(
        store, actor=ACTOR, owner_id=clinic["owner_id"], name="Miso", species="cat"
    )
    make_plan(store, clinic, animal_id=other["id"], starts_on="2025-12-01", review_on="2026-01-05")
    assert overdue_reviews(store, as_of="2026-01-05") == []
    overdue = overdue_reviews(store, as_of="2026-01-20")
    assert [p["animal_name"] for p in overdue] == ["Miso", "Biscuit"]
    assert [p["days_overdue"] for p in overdue] == [15, 5]
    change_nutrition_plan_status(store, actor=ACTOR, plan_id=plan["id"], new_status="paused")
    assert [p["animal_name"] for p in overdue_reviews(store, as_of="2026-01-20")] == ["Miso"]
    with pytest.raises(ValidationError, match="limit"):
        overdue_reviews(store, as_of="2026-01-20", limit=0)


def test_transfer_export_only_and_health_counts(
    store: Store, clinic: dict[str, int], tmp_path: Path
) -> None:
    plan = make_plan(store, clinic)
    weigh(store, clinic, "2026-01-01", 10000)
    review(store, clinic, plan["id"])
    counts = health_report(store)["counts"]
    assert counts["nutrition_plans"] == 1 and counts["weight_entries"] == 1
    assert counts["plan_reviews"] == 1
    for entity in ("nutrition_plans", "weight_entries", "plan_reviews"):
        out = tmp_path / f"{entity}.json"
        result = export_entity(store, entity=entity, export_format="json", out_path=str(out))
        assert result["rows"] == 1
        assert json.loads(out.read_text(encoding="utf-8"))[0]["id"] == 1
        with pytest.raises(ValidationError, match="not importable"):
            import_entity(store, actor=ACTOR, entity=entity, import_format="json", in_path=str(out))


def test_nutrition_through_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "clinic.db"
    ok_cli_as(db, ACTOR, "init")
    ok_cli_as(db, ACTOR, "owner", "add", "--name", "Ada", "--email", "ada@example.com")
    ok_cli_as(
        db,
        ACTOR,
        "animal",
        "add",
        "--owner-id",
        "1",
        "--name",
        "Biscuit",
        "--species",
        "dog",
        "--weight-grams",
        "10000",
    )
    ok_cli_as(
        db,
        ACTOR,
        "staff",
        "add",
        "--name",
        "Grace",
        "--role",
        "veterinarian",
        "--email",
        "grace@example.com",
    )
    plan = ok_json_as(
        db,
        ACTOR,
        capsys,
        "nutrition-plan",
        "add",
        "--animal-id",
        "1",
        "--veterinarian-id",
        "1",
        "--goal",
        "lose",
        "--start-weight-grams",
        "10000",
        "--target-weight-grams",
        "8000",
        "--daily-kcal",
        "400",
        "--food-name",
        "Weight control",
        "--grams-per-day",
        "120",
        "--starts-on",
        "2026-01-01",
        "--review-on",
        "2026-01-15",
    )
    assert isinstance(plan, dict) and plan["status"] == "active"
    # A second active plan conflicts (exit 1); a bad direction is input (exit 2).
    assert (
        run_cli_as(
            db,
            ACTOR,
            "nutrition-plan",
            "add",
            "--animal-id",
            "1",
            "--veterinarian-id",
            "1",
            "--goal",
            "lose",
            "--start-weight-grams",
            "10000",
            "--target-weight-grams",
            "8000",
            "--daily-kcal",
            "400",
            "--food-name",
            "X",
            "--grams-per-day",
            "120",
            "--starts-on",
            "2026-01-01",
            "--review-on",
            "2026-01-15",
        )
        == 1
    )
    capsys.readouterr()
    assert (
        run_cli_as(
            db,
            ACTOR,
            "nutrition-plan",
            "add",
            "--animal-id",
            "1",
            "--veterinarian-id",
            "1",
            "--goal",
            "gain",
            "--start-weight-grams",
            "10000",
            "--target-weight-grams",
            "8000",
            "--daily-kcal",
            "400",
            "--food-name",
            "X",
            "--grams-per-day",
            "120",
            "--starts-on",
            "2026-01-01",
            "--review-on",
            "2026-01-15",
        )
        == 2
    )
    capsys.readouterr()
    ok_cli_as(
        db,
        ACTOR,
        "weight",
        "record",
        "--animal-id",
        "1",
        "--recorded-on",
        "2026-01-01",
        "--weight-grams",
        "10000",
        "--body-condition-score",
        "7",
    )
    ok_cli_as(
        db,
        ACTOR,
        "weight",
        "record",
        "--animal-id",
        "1",
        "--recorded-on",
        "2026-01-15",
        "--weight-grams",
        "9300",
    )
    progress = ok_json_as(
        db, ACTOR, capsys, "nutrition-plan", "progress", "1", "--as-of", "2026-01-20"
    )
    assert isinstance(progress, dict) and progress["percent_of_goal"] == 35.0
    assert progress["projected_target_on"] == "2026-02-10"
    overdue = ok_json_as(db, ACTOR, capsys, "nutrition-plan", "overdue", "--as-of", "2026-01-20")
    assert isinstance(overdue, list) and overdue[0]["days_overdue"] == 5
    reviewed = ok_json_as(
        db,
        ACTOR,
        capsys,
        "nutrition-plan",
        "review",
        "1",
        "--reviewer-id",
        "1",
        "--reviewed-on",
        "2026-01-20",
        "--decision",
        "adjust",
        "--new-daily-kcal",
        "350",
        "--next-review-on",
        "2026-02-15",
    )
    assert isinstance(reviewed, dict) and reviewed["plan"]["daily_kcal"] == 350
    shown = ok_json_as(db, ACTOR, capsys, "nutrition-plan", "show", "1")
    assert isinstance(shown, dict) and shown["daily_kcal"] == 350
    listing = ok_json_as(db, ACTOR, capsys, "nutrition-plan", "list", "--status", "active")
    assert isinstance(listing, list) and len(listing) == 1
    reviews = ok_json_as(db, ACTOR, capsys, "nutrition-plan", "reviews", "1")
    assert isinstance(reviews, list) and reviews[0]["decision"] == "adjust"
    weights = ok_json_as(db, ACTOR, capsys, "weight", "list", "--animal-id", "1")
    assert isinstance(weights, list) and len(weights) == 2
    ok_cli_as(db, ACTOR, "nutrition-plan", "pause", "1")
    ok_cli_as(db, ACTOR, "nutrition-plan", "resume", "1")
    assert run_cli_as(db, ACTOR, "nutrition-plan", "achieve", "1") == 1
    capsys.readouterr()
    ok_cli_as(db, ACTOR, "nutrition-plan", "cancel", "1", "--reason", "owner declined")
