"""Client feedback surveys and their rating/NPS summaries.

A survey is one client's verdict on one branch after a visit: a
1-5 rating always, an optional 0-10 NPS score, an optional
comment and the visit named as free text, because surveys arrive
from outside systems that do not know visit ids. Summaries derive
everything in SQL - rating averages, promoter/passive/detractor
counts and NPS as promoters minus detractors over scored surveys
- per branch and per source, zero rows included, optionally
scoped to a submission period.
"""

from __future__ import annotations

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import (
    fetch_filtered,
    insert_created,
    mutation,
    now_iso,
    result_getter,
)
from vetora.common_summaries import fetch_branch_summary, fetch_period_dimension
from vetora.complaints import require_client_animal
from vetora.results_complaints import (
    BranchFeedbackDistribution,
    BranchFeedbackSummary,
    FeedbackSurvey,
    SourceFeedbackSummary,
    branch_feedback_distribution_from_row,
    branch_feedback_summary_from_row,
    feedback_survey_from_row,
    source_feedback_summary_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_period_bounds,
    optional_text,
    past_instant_or_now,
    require_bounded_int,
    require_choice,
    require_optional_ids,
)

SOURCES = ("in_clinic", "email", "sms", "phone", "online", "other")

FEEDBACK_SELECT = (
    "SELECT f.id, f.owner_id, o.full_name AS owner_name, f.animal_id,"
    " a.name AS animal_name, f.branch_id, b.code AS branch_code,"
    " f.visit_reference, f.rating, f.nps_score, f.comment,"
    " f.submitted_at, f.source, f.created_by, f.created_at"
    " FROM feedback_surveys f JOIN owners o ON o.id = f.owner_id"
    " LEFT JOIN animals a ON a.id = f.animal_id"
    " JOIN branches b ON b.id = f.branch_id"
)

# The aggregate block both summaries share, over alias ``f``: NPS
# is promoters (9-10) minus detractors (0-6) as a percentage of
# scored surveys, NULL when none scored - never a fabricated zero.
_COUNTS = (
    " COUNT(f.id) AS surveys, AVG(f.rating) AS average_rating,"
    " COALESCE(SUM(f.nps_score >= 9), 0) AS promoters,"
    " COALESCE(SUM(f.nps_score BETWEEN 7 AND 8), 0) AS passives,"
    " COALESCE(SUM(f.nps_score <= 6), 0) AS detractors,"
    " COUNT(f.nps_score) AS nps_responses,"
    " CASE WHEN COUNT(f.nps_score) = 0 THEN NULL"
    " ELSE ROUND(100.0 * (SUM(f.nps_score >= 9) - SUM(f.nps_score <= 6))"
    " / COUNT(f.nps_score)) END AS nps"
)
_PERIOD = (
    " AND (:start IS NULL OR f.submitted_at >= :start)"
    " AND (:end IS NULL OR f.submitted_at < :end)"
)
_PERIOD_WHERE = (
    "(:start IS NULL OR f.submitted_at >= :start)",
    "(:end IS NULL OR f.submitted_at < :end)",
)


def record_feedback(
    store: Store,
    *,
    actor: str,
    owner_id: int,
    rating: int,
    animal_id: int | None = None,
    branch: str | int | None = None,
    visit_reference: str | None = None,
    nps_score: int | None = None,
    comment: str | None = None,
    submitted_at: str | None = None,
    source: str = "in_clinic",
) -> FeedbackSurvey:
    """Record one survey; rating 1-5, NPS 0-10 when given."""
    with mutation(store, actor) as actor:
        require_bounded_int(rating, field="rating", minimum=1, maximum=5)
        if nps_score is not None:
            require_bounded_int(nps_score, field="nps score", minimum=0, maximum=10)
        require_choice(source, SOURCES, field="source")
        require_client_animal(store, owner_id, animal_id)
        site = resolve_branch(store, branch)
        clean_reference = optional_text(visit_reference, field="visit reference", max_length=120)
        clean_comment = optional_text(comment, field="comment", max_length=2000)
        submitted = past_instant_or_now(submitted_at, field="submitted at")
        survey_id = insert_created(
            store,
            "INSERT INTO feedback_surveys (owner_id, animal_id, branch_id,"
            " visit_reference, rating, nps_score, comment, submitted_at,"
            " source, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                owner_id,
                animal_id,
                site["id"],
                clean_reference,
                rating,
                nps_score,
                clean_comment,
                submitted,
                source,
                actor,
                now_iso(),
            ),
            actor=actor,
            entity="feedback_survey",
            detail=f"rating {rating} via {source}",
        )
    return get_feedback(store, survey_id)


get_feedback = result_getter(FEEDBACK_SELECT, "f", "feedback survey", feedback_survey_from_row)


def list_feedback(
    store: Store,
    *,
    owner_id: int | None = None,
    animal_id: int | None = None,
    branch: str | int | None = None,
    source: str | None = None,
    min_rating: int | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    limit: int = 200,
) -> list[FeedbackSurvey]:
    """Surveys, newest submission first."""
    require_choice(source, SOURCES, field="source")
    if min_rating is not None:
        require_bounded_int(min_rating, field="min rating", minimum=1, maximum=5)
    require_optional_ids(owner_id=owner_id, animal_id=animal_id)
    start, end = optional_period_bounds(from_date, to_date)
    return fetch_filtered(
        store,
        FEEDBACK_SELECT,
        {
            "owner_id": ("f.owner_id = :owner_id", owner_id),
            "animal_id": ("f.animal_id = :animal_id", animal_id),
            "branch_id": ("f.branch_id = :branch_id", branch_filter_id(store, branch)),
            "source": ("f.source = :source", source),
            "min_rating": ("f.rating >= :min_rating", min_rating),
        },
        extra_where=_PERIOD_WHERE,
        params={"start": start, "end": end},
        order="f.submitted_at DESC, f.id DESC",
        convert=feedback_survey_from_row,
        limit=limit,
    )


def branch_feedback_summary(
    store: Store,
    *,
    from_date: str | None = None,
    to_date: str | None = None,
) -> list[BranchFeedbackSummary]:
    """Rating and NPS per branch, zeroes included."""
    start, end = optional_period_bounds(from_date, to_date)
    return fetch_branch_summary(
        store,
        _COUNTS,
        " LEFT JOIN feedback_surveys f ON f.branch_id = br.id" + _PERIOD,
        {"start": start, "end": end},
        branch_feedback_summary_from_row,
    )


def source_feedback_summary(
    store: Store,
    *,
    branch: str | int | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
) -> list[SourceFeedbackSummary]:
    """Rating and NPS per survey source, zeroes included."""
    return fetch_period_dimension(
        store,
        SOURCES,
        "source",
        _COUNTS,
        table="feedback_surveys",
        alias="f",
        time_column="submitted_at",
        convert=source_feedback_summary_from_row,
        branch=branch,
        from_date=from_date,
        to_date=to_date,
    )


def detractor_feedback(
    store: Store,
    *,
    branch: str | int | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    limit: int = 200,
) -> list[FeedbackSurvey]:
    """Unhappy clients to follow up: rating 1-2 or NPS detractors.

    Newest first, so the freshest unhappy client is called back
    before the trail goes cold; a survey with no NPS score still
    qualifies on its rating alone.
    """
    start, end = optional_period_bounds(from_date, to_date)
    return fetch_filtered(
        store,
        FEEDBACK_SELECT,
        {"branch_id": ("f.branch_id = :branch_id", branch_filter_id(store, branch))},
        extra_where=("(f.rating <= 2 OR f.nps_score <= 6)", *_PERIOD_WHERE),
        params={"start": start, "end": end},
        order="f.submitted_at DESC, f.id DESC",
        convert=feedback_survey_from_row,
        limit=limit,
    )


def branch_feedback_distribution(
    store: Store,
    *,
    from_date: str | None = None,
    to_date: str | None = None,
) -> list[BranchFeedbackDistribution]:
    """Rating spread and NPS bands per branch, zeroes included.

    The branch summary's averages can hide a polarised branch - half
    delighted, half furious averages like contentment - so this
    spreads the same surveys over the five ratings and the three
    NPS bands, with the unhappy (1-2) and delighted (5) shares the
    practice actually manages. Unscored surveys are counted apart
    rather than silently dropped from the bands.
    """
    start, end = optional_period_bounds(from_date, to_date)
    counts = (
        " COUNT(f.id) AS surveys,"
        + "".join(
            f" COALESCE(SUM(f.rating = {rating}), 0) AS rating_{rating},"
            for rating in (1, 2, 3, 4, 5)
        )
        + " CASE WHEN COUNT(f.id) > 0 THEN ROUND("
        "100.0 * SUM(f.rating <= 2) / COUNT(f.id), 1) END AS unhappy_pct,"
        " CASE WHEN COUNT(f.id) > 0 THEN ROUND("
        "100.0 * SUM(f.rating = 5) / COUNT(f.id), 1) END AS delighted_pct,"
        " COALESCE(SUM(f.nps_score >= 9), 0) AS promoters,"
        " COALESCE(SUM(f.nps_score BETWEEN 7 AND 8), 0) AS passives,"
        " COALESCE(SUM(f.nps_score <= 6), 0) AS detractors,"
        " COALESCE(SUM(f.id IS NOT NULL AND f.nps_score IS NULL), 0)"
        " AS unscored"
    )
    return fetch_branch_summary(
        store,
        counts,
        " LEFT JOIN feedback_surveys f ON f.branch_id = br.id" + _PERIOD,
        {"start": start, "end": end},
        branch_feedback_distribution_from_row,
    )
