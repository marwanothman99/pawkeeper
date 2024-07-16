"""CLI surface for nutrition plans and weights; parsing only."""

from __future__ import annotations

import argparse
from typing import Any

from vetora.cli_dispatch import Spec, add_group, add_status_verbs, dispatch_table
from vetora.nutrition import (
    GOALS,
    PLAN_STATUSES,
    WEIGHT_SOURCES,
    change_nutrition_plan_status,
    create_nutrition_plan,
    get_nutrition_plan,
    list_nutrition_plans,
)
from vetora.nutrition_progress import (
    REVIEW_DECISIONS,
    list_plan_reviews,
    overdue_reviews,
    plan_progress,
    review_nutrition_plan,
)
from vetora.nutrition_weights import list_weight_entries, record_weight
from vetora.store import Store

_STATUS_VERBS = {"pause": "paused", "resume": "active"}


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    plan = add_group(commands, "nutrition-plan", "nutrition and weight-management plans")
    add = plan.add_parser("add", help="start a nutrition plan for an animal")
    add.add_argument("--animal-id", type=int, required=True)
    add.add_argument("--veterinarian-id", type=int, required=True)
    add.add_argument("--goal", choices=GOALS, required=True)
    add.add_argument("--start-weight-grams", type=int, required=True)
    add.add_argument("--target-weight-grams", type=int, required=True)
    add.add_argument("--daily-kcal", type=int, required=True)
    add.add_argument("--food-name", required=True)
    add.add_argument("--grams-per-day", type=int, required=True)
    add.add_argument("--starts-on", required=True, help="YYYY-MM-DD")
    add.add_argument("--review-on", required=True, help="YYYY-MM-DD")
    listing = plan.add_parser("list", help="list nutrition plans")
    listing.add_argument("--animal-id", type=int)
    listing.add_argument("--status", choices=PLAN_STATUSES)
    listing.add_argument("--goal", choices=GOALS)
    listing.add_argument("--limit", type=int, default=200)
    show = plan.add_parser("show", help="show one nutrition plan")
    show.add_argument("plan_id", type=int)
    add_status_verbs(plan, _STATUS_VERBS, id_dest="plan_id", noun="a nutrition plan")
    for verb in ("cancel", "achieve"):
        closing = plan.add_parser(verb, help=f"{verb} a nutrition plan")
        closing.add_argument("plan_id", type=int)
        closing.add_argument("--reason")
    review = plan.add_parser("review", help="review a plan and decide its next step")
    review.add_argument("plan_id", type=int)
    review.add_argument("--reviewer-id", type=int, required=True)
    review.add_argument("--reviewed-on", required=True, help="YYYY-MM-DD")
    review.add_argument("--decision", choices=REVIEW_DECISIONS, required=True)
    review.add_argument("--new-daily-kcal", type=int)
    review.add_argument("--next-review-on", help="YYYY-MM-DD")
    review.add_argument("--notes")
    reviews = plan.add_parser("reviews", help="list a plan's reviews")
    reviews.add_argument("plan_id", type=int)
    overdue = plan.add_parser("overdue", help="active plans past their review date")
    overdue.add_argument("--as-of", help="YYYY-MM-DD (default today, UTC)")
    overdue.add_argument("--limit", type=int, default=200)
    progress = plan.add_parser("progress", help="progress towards the target weight")
    progress.add_argument("plan_id", type=int)
    progress.add_argument("--as-of", help="YYYY-MM-DD (default today, UTC)")

    weight = add_group(commands, "weight", "append-only weight history")
    record = weight.add_parser("record", help="record a weight for an animal")
    record.add_argument("--animal-id", type=int, required=True)
    record.add_argument("--recorded-on", required=True, help="YYYY-MM-DD")
    record.add_argument("--weight-grams", type=int, required=True)
    record.add_argument("--body-condition-score", type=int, help="1-9 scale")
    record.add_argument("--source", choices=WEIGHT_SOURCES, default="manual")
    record.add_argument("--plan-id", type=int)
    record.add_argument("--visit-id", type=int)
    listing = weight.add_parser("list", help="list weight entries")
    listing.add_argument("--animal-id", type=int)
    listing.add_argument("--plan-id", type=int)
    listing.add_argument("--limit", type=int, default=200)


_SPECS: dict[tuple[str, str], Spec] = {
    ("nutrition-plan", "add"): (
        create_nutrition_plan,
        (
            "animal_id",
            "veterinarian_id",
            "goal",
            "start_weight_grams",
            "target_weight_grams",
            "daily_kcal",
            "food_name",
            "grams_per_day",
            "starts_on",
            "review_on",
        ),
        True,
    ),
    ("nutrition-plan", "list"): (
        list_nutrition_plans,
        ("animal_id", "status", "goal", "limit"),
        False,
    ),
    ("nutrition-plan", "show"): (get_nutrition_plan, ("plan_id",), False),
    **{
        ("nutrition-plan", verb): (change_nutrition_plan_status, ("plan_id", "target_status"), True)
        for verb in _STATUS_VERBS
    },
    ("nutrition-plan", "cancel"): (
        change_nutrition_plan_status,
        ("plan_id", "reason"),
        True,
        {"new_status": "cancelled"},
    ),
    ("nutrition-plan", "achieve"): (
        change_nutrition_plan_status,
        ("plan_id", "reason"),
        True,
        {"new_status": "achieved"},
    ),
    ("nutrition-plan", "review"): (
        review_nutrition_plan,
        (
            "plan_id",
            "reviewer_id",
            "reviewed_on",
            "decision",
            "new_daily_kcal",
            "next_review_on",
            "notes",
        ),
        True,
    ),
    ("nutrition-plan", "reviews"): (list_plan_reviews, ("plan_id",), False),
    ("nutrition-plan", "overdue"): (overdue_reviews, ("as_of", "limit"), False),
    ("nutrition-plan", "progress"): (plan_progress, ("plan_id", "as_of"), False),
    ("weight", "record"): (
        record_weight,
        (
            "animal_id",
            "recorded_on",
            "weight_grams",
            "body_condition_score",
            "source",
            "plan_id",
            "visit_id",
        ),
        True,
    ),
    ("weight", "list"): (list_weight_entries, ("animal_id", "plan_id", "limit"), False),
}
_RENAMES = {("nutrition-plan", verb): {"target_status": "new_status"} for verb in _STATUS_VERBS}


def handle(store: Store, args: argparse.Namespace) -> Any | None:
    return dispatch_table(store, args, _SPECS, _RENAMES)
