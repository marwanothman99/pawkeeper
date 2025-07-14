"""Behaviour assessments and their per-dimension trend.

An assessment scores one animal 0-5 on fear, aggression, anxiety,
sociability and handling - 0 is none of the trait or fully at ease,
5 is severe - in one context (``clinic``, ``home`` or ``boarding``),
because context changes the animal in front of you and a trend that
mixes contexts measures the diary, not the dog. Any active staff
member may assess: the practice has no behaviourist role, and a
nurse or receptionist who handled the animal is exactly who saw it;
the assessor is named on the record either way. Assessments are
append-only history - a reassessment is a new row - and the trend
aggregates first, latest, minimum, maximum, average and change per
dimension in SQL, optionally within one context.
"""

from __future__ import annotations

from vetora.common import audit_now, fetch_results, insert_row, now_iso, result_getter
from vetora.registry import get_animal, require_active_staff
from vetora.results_behaviour import (
    BehaviourAssessment,
    BehaviourTrend,
    DimensionTrend,
    assessment_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_past_date,
    require_actor,
    require_bounded_int,
    require_choice,
    require_limit,
)

ASSESSMENT_CONTEXTS = ("clinic", "home", "boarding")
DIMENSIONS = ("fear", "aggression", "anxiety", "sociability", "handling")
SCORE_MINIMUM = 0
SCORE_MAXIMUM = 5

ASSESSMENT_SELECT = (
    "SELECT b.id, b.animal_id, a.name AS animal_name, a.species,"
    " b.assessed_by, s.full_name AS assessed_by_name, b.assessed_on,"
    " b.context, b.fear_score, b.aggression_score, b.anxiety_score,"
    " b.sociability_score, b.handling_score, b.notes, b.created_by,"
    " b.created_at FROM behaviour_assessments b"
    " JOIN animals a ON a.id = b.animal_id"
    " JOIN staff s ON s.id = b.assessed_by"
)


def require_dimension_score(value: int, *, dimension: str) -> int:
    """One 0-5 dimension score; booleans are not scores."""
    return require_bounded_int(
        value, field=f"{dimension} score", minimum=SCORE_MINIMUM, maximum=SCORE_MAXIMUM
    )


def record_assessment(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    assessed_by: int,
    assessed_on: str,
    context: str,
    fear_score: int,
    aggression_score: int,
    anxiety_score: int,
    sociability_score: int,
    handling_score: int,
    notes: str | None = None,
) -> BehaviourAssessment:
    actor = require_actor(actor)
    require_choice(context, ASSESSMENT_CONTEXTS, field="context")
    assessed = parse_past_date(assessed_on, field="assessed on")
    scores = {
        dimension: require_dimension_score(value, dimension=dimension)
        for dimension, value in zip(
            DIMENSIONS,
            (fear_score, aggression_score, anxiety_score, sociability_score, handling_score),
            strict=True,
        )
    }
    clean_notes = optional_text(notes, field="notes", max_length=1000)
    with store.transaction():
        get_animal(store, animal_id)
        require_active_staff(store, assessed_by)
        assessment_id = insert_row(
            store,
            "INSERT INTO behaviour_assessments (animal_id, assessed_by,"
            " assessed_on, context, fear_score, aggression_score,"
            " anxiety_score, sociability_score, handling_score, notes,"
            " created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                animal_id,
                assessed_by,
                assessed.isoformat(),
                context,
                *(scores[dimension] for dimension in DIMENSIONS),
                clean_notes,
                actor,
                now_iso(),
            ),
        )
        audit_now(store, actor, "record", "behaviour_assessment", assessment_id, context)
    return get_assessment(store, assessment_id)


get_assessment = result_getter(
    ASSESSMENT_SELECT, "b", "behaviour assessment", assessment_from_row, id_field="assessment id"
)


def list_assessments(
    store: Store,
    *,
    animal_id: int | None = None,
    context: str | None = None,
    limit: int = 200,
) -> list[BehaviourAssessment]:
    require_choice(context, ASSESSMENT_CONTEXTS, field="context", include_value=False)
    require_limit(limit)
    if animal_id is not None:
        get_animal(store, animal_id)
    return fetch_results(
        store,
        ASSESSMENT_SELECT + " WHERE (? IS NULL OR b.animal_id = ?)"
        " AND (? IS NULL OR b.context = ?)"
        " ORDER BY b.assessed_on, b.id LIMIT ?",
        (animal_id, animal_id, context, context, limit),
        convert=assessment_from_row,
    )


def _dimension_sql(dimension: str) -> str:
    """First/latest/min/max/average for one score column, in SQL.

    ``dimension`` is a closed literal from ``DIMENSIONS``, never
    input; first and latest order by assessed date then id, so two
    assessments on one day still have a definite direction.
    """
    column = f"{dimension}_score"
    scope = "FROM behaviour_assessments WHERE animal_id = ? AND (? IS NULL OR context = ?)"
    order = "ORDER BY assessed_on, id LIMIT 1"
    return (
        f"(SELECT {column} {scope} {order}) AS {dimension}_first,"
        f" (SELECT {column} {scope} ORDER BY assessed_on DESC, id DESC LIMIT 1)"
        f" AS {dimension}_latest,"
        f" (SELECT MIN({column}) {scope}) AS {dimension}_minimum,"
        f" (SELECT MAX({column}) {scope}) AS {dimension}_maximum,"
        f" (SELECT ROUND(AVG({column}), 2) {scope}) AS {dimension}_average"
    )


def assessment_trend(store: Store, *, animal_id: int, context: str | None = None) -> BehaviourTrend:
    """Per-dimension trend for one animal, optionally in one context."""
    require_choice(context, ASSESSMENT_CONTEXTS, field="context", include_value=False)
    animal = get_animal(store, animal_id)
    scope = "FROM behaviour_assessments WHERE animal_id = ? AND (? IS NULL OR context = ?)"
    aggregates = ", ".join(_dimension_sql(dimension) for dimension in DIMENSIONS)
    row = store.connection.execute(
        f"SELECT COUNT(*) AS assessments,"
        f" (SELECT MIN(assessed_on) {scope}) AS first_assessed_on,"
        f" (SELECT MAX(assessed_on) {scope}) AS latest_assessed_on,"
        f" {aggregates} {scope}",
        # Every scoped subquery binds (animal, context, context); the
        # outer FROM binds the same triple once more.
        (animal_id, context, context) * (2 + 5 * len(DIMENSIONS) + 1),
    ).fetchone()
    trend: dict[str, DimensionTrend] = {}
    for dimension in DIMENSIONS:
        first = row[f"{dimension}_first"]
        latest = row[f"{dimension}_latest"]
        trend[dimension] = {
            "first": first,
            "latest": latest,
            "minimum": row[f"{dimension}_minimum"],
            "maximum": row[f"{dimension}_maximum"],
            "average": row[f"{dimension}_average"],
            "change": None if first is None else int(latest) - int(first),
        }
    return {
        "animal_id": animal_id,
        "animal_name": str(animal["name"]),
        "species": str(animal["species"]),
        "context": context,
        "assessments": int(row["assessments"]),
        "first_assessed_on": row["first_assessed_on"],
        "latest_assessed_on": row["latest_assessed_on"],
        "fear": trend["fear"],
        "aggression": trend["aggression"],
        "anxiety": trend["anxiety"],
        "sociability": trend["sociability"],
        "handling": trend["handling"],
    }
