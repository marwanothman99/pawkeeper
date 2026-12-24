"""Training progress: first-three vs last-three and the slope.

Progress reads a plan's session scores in date order and compares
the first three sessions with the last three - overlapping windows
when fewer than six sessions exist, which the report shows rather
than hides - and fits a least-squares slope of score on session
rank, all in one SQL pass. With no sessions the averages are null,
not zero; with one session there is an average but no slope,
because a single point has no direction.
"""

from __future__ import annotations

from pawkeeper.behaviour_training import get_training_plan
from pawkeeper.results_behaviour import TrainingProgress
from pawkeeper.store import Store

# Progress in one SQL pass: sessions numbered in date order, the
# first/last three averaged by rank, and the least-squares slope of
# score on rank from the aggregate sums. Ranks start at 0; the slope
# denominator is zero below two sessions, hence the CASE.
_PROGRESS_SQL = (
    "WITH ranked AS ("
    " SELECT score, duration_minutes, session_on,"
    "  ROW_NUMBER() OVER (ORDER BY session_on, id) - 1 AS rank,"
    "  COUNT(*) OVER () AS total"
    " FROM training_sessions WHERE plan_id = ?)"
    " SELECT COUNT(*) AS sessions,"
    "  COALESCE(SUM(duration_minutes), 0) AS total_minutes,"
    "  ROUND(AVG(score), 2) AS average_score,"
    "  ROUND(AVG(CASE WHEN rank < 3 THEN score END), 2) AS first_three_average,"
    "  ROUND(AVG(CASE WHEN rank >= total - 3 THEN score END), 2)"
    "   AS last_three_average,"
    "  CASE WHEN COUNT(*) < 2 THEN NULL ELSE ROUND("
    "   (COUNT(*) * SUM(rank * score) - SUM(rank) * SUM(score)) * 1.0"
    "   / (COUNT(*) * SUM(rank * rank) - SUM(rank) * SUM(rank)), 4) END"
    "   AS slope_per_session,"
    "  MIN(session_on) AS first_session_on, MAX(session_on) AS last_session_on"
    " FROM ranked"
)


def training_progress(store: Store, *, plan_id: int) -> TrainingProgress:
    """First-three vs last-three averages and slope for one plan."""
    plan = get_training_plan(store, plan_id)
    row = store.connection.execute(_PROGRESS_SQL, (plan_id,)).fetchone()
    first = row["first_three_average"]
    last = row["last_three_average"]
    return {
        "plan_id": plan_id,
        "animal_id": plan["animal_id"],
        "animal_name": plan["animal_name"],
        "goal": plan["goal"],
        "method": plan["method"],
        "status": plan["status"],
        "sessions": int(row["sessions"]),
        "total_minutes": int(row["total_minutes"]),
        "average_score": row["average_score"],
        "first_three_average": first,
        "last_three_average": last,
        "improvement": None if first is None else round(float(last) - float(first), 2),
        "slope_per_session": row["slope_per_session"],
        "first_session_on": row["first_session_on"],
        "last_session_on": row["last_session_on"],
    }
