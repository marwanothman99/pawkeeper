"""Triage listing and the later disposition.

The disposition is set once, stamped, and final: an assessment that
already carries one refuses another, dead on arrival can only be
recorded at assessment time (it is a fact about the door), and an
animal deceased since assessment can no longer be dispositioned.
"""

from __future__ import annotations

from vetora.branches import branch_filter_id
from vetora.common import audit_now, fetch_limited, now_iso
from vetora.errors import InvalidStateError, ValidationError
from vetora.registry import get_animal
from vetora.results_triage import TriageAssessment, assessment_from_row
from vetora.store import Store
from vetora.triage import (
    ASSESSMENT_SELECT,
    DISPOSITIONS,
    LATER_DISPOSITIONS,
    check_admission_link,
    get_assessment,
)
from vetora.validation import (
    format_instant,
    parse_instant,
    require_actor,
    require_bounded_int,
    require_choice,
)


def list_assessments(
    store: Store,
    *,
    animal_id: int | None = None,
    branch: str | int | None = None,
    category: int | None = None,
    disposition: str | None = None,
    pending_only: bool = False,
    limit: int = 200,
) -> list[TriageAssessment]:
    if category is not None:
        require_bounded_int(category, field="category", minimum=1, maximum=5)
    require_choice(disposition, DISPOSITIONS, field="disposition")
    if animal_id is not None:
        get_animal(store, animal_id)
    branch_id = branch_filter_id(store, branch)
    return fetch_limited(
        store,
        ASSESSMENT_SELECT + " WHERE (:animal IS NULL OR t.animal_id = :animal)"
        " AND (:branch IS NULL OR t.branch_id = :branch)"
        " AND (:category IS NULL OR t.category = :category)"
        " AND (:disposition IS NULL OR t.disposition = :disposition)"
        " AND (:pending = 0 OR t.disposition IS NULL)"
        " ORDER BY t.category, t.assessed_at, t.id",
        {
            "animal": animal_id,
            "branch": branch_id,
            "category": category,
            "disposition": disposition,
            "pending": int(pending_only),
        },
        assessment_from_row,
        limit,
    )


def set_disposition(
    store: Store,
    *,
    actor: str,
    assessment_id: int,
    disposition: str,
    disposition_at: str | None = None,
    admission_id: int | None = None,
) -> TriageAssessment:
    actor = require_actor(actor)
    require_choice(disposition, LATER_DISPOSITIONS, field="disposition")
    if admission_id is not None and disposition != "admit":
        raise ValidationError("only an admit disposition links an admission")
    stamp = (
        format_instant(parse_instant(disposition_at, field="disposition at"))
        if disposition_at is not None
        else now_iso()
    )
    if stamp > now_iso():
        raise ValidationError("disposition at must not be in the future")
    with store.transaction():
        assessment = get_assessment(store, assessment_id)
        if assessment["disposition"] is not None:
            raise InvalidStateError(
                f"triage assessment {assessment_id} already has disposition"
                f" {assessment['disposition']}; a disposition is final"
            )
        if stamp < assessment["assessed_at"]:
            raise ValidationError("disposition at must not be before the assessment")
        animal = get_animal(store, assessment["animal_id"])
        if animal["deceased"]:
            raise InvalidStateError(
                f"animal {assessment['animal_id']} is deceased; the pending"
                " triage assessment can no longer be dispositioned"
            )
        if admission_id is not None:
            check_admission_link(
                store,
                admission_id,
                animal_id=assessment["animal_id"],
                branch_id=assessment["branch_id"],
                assessed_at=assessment["assessed_at"],
            )
        store.connection.execute(
            "UPDATE triage_assessments SET disposition = ?, disposition_at = ?,"
            " admission_id = ? WHERE id = ?",
            (disposition, stamp, admission_id, assessment_id),
        )
        audit_now(store, actor, "disposition", "triage_assessment", assessment_id, disposition)
    return get_assessment(store, assessment_id)
