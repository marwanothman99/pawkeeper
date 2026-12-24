"""Chronic-care reporting: one condition in detail, one animal whole.

The summary answers how each of an animal's conditions is being
managed as of a date: the latest reading per metric, the share of
target-comparable readings inside the target range, adherence over
the 30 days ending at the as-of date, open flares and how overdue
the review is. Percentages are computed in SQL; a condition with no
comparable readings or no adherence logs reports ``None``, not a
flattering zero or hundred.
"""

from __future__ import annotations

from datetime import timedelta

from pawkeeper.chronic import get_condition, list_conditions
from pawkeeper.chronic_adherence import condition_adherence_percent
from pawkeeper.chronic_medication import list_schedules
from pawkeeper.chronic_monitoring import latest_readings, list_flares
from pawkeeper.registry import get_animal
from pawkeeper.results_chronic import (
    ChronicConditionDetail,
    ChronicSummary,
    ConditionSummary,
)
from pawkeeper.store import Store
from pawkeeper.validation import overdue_days, parse_as_of

ADHERENCE_WINDOW_DAYS = 30


def condition_detail(store: Store, condition_id: int) -> ChronicConditionDetail:
    return {
        "condition": get_condition(store, condition_id),
        "latest_readings": latest_readings(store, condition_id),
        "schedules": list_schedules(store, condition_id=condition_id),
        "flares": list_flares(store, condition_id=condition_id),
    }


def _condition_summary(store: Store, condition_id: int, *, as_of: str) -> ConditionSummary:
    today = parse_as_of(as_of)
    condition = get_condition(store, condition_id)
    tallies = store.connection.execute(
        "SELECT COUNT(r.id),"
        " COALESCE(SUM(r.metric = c.target_metric"
        "   AND r.unit = c.target_unit), 0),"
        " COALESCE(SUM(r.metric = c.target_metric"
        "   AND r.unit = c.target_unit"
        "   AND r.value_milli BETWEEN c.target_low_milli"
        "       AND c.target_high_milli), 0),"
        " (SELECT COUNT(*) FROM flare_episodes f"
        "   WHERE f.condition_id = c.id AND f.ended_on IS NULL)"
        " FROM chronic_conditions c"
        " LEFT JOIN monitoring_readings r ON r.condition_id = c.id"
        " WHERE c.id = ? GROUP BY c.id",
        (condition_id,),
    ).fetchone()
    comparable, in_target = int(tallies[1]), int(tallies[2])
    return {
        "condition": condition,
        "latest_readings": latest_readings(store, condition_id),
        "readings": int(tallies[0]),
        "in_target_percent": (round(100.0 * in_target / comparable, 2) if comparable else None),
        "adherence_percent": condition_adherence_percent(
            store,
            condition_id,
            start=today - timedelta(days=ADHERENCE_WINDOW_DAYS - 1),
            end=today,
        ),
        "open_flares": int(tallies[3]),
        "review_overdue_days": (
            0
            if condition["status"] == "resolved"
            else overdue_days(today, condition["next_review_on"], field="next review on")
        ),
    }


def chronic_summary(store: Store, *, animal_id: int, as_of: str | None = None) -> ChronicSummary:
    """Every condition of one animal with its management position."""
    animal = get_animal(store, animal_id)
    today = parse_as_of(as_of)
    conditions = list_conditions(store, animal_id=animal_id, limit=1000)
    return {
        "animal_id": animal_id,
        "animal_name": animal["name"],
        "as_of": today.isoformat(),
        "conditions": [
            _condition_summary(store, condition["id"], as_of=today.isoformat())
            for condition in conditions
        ],
    }
