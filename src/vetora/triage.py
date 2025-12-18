"""Emergency triage assessments: category, vitals snapshot, disposition.

The scale is five categories - 1 red (resuscitation), 2 orange
(emergency), 3 yellow (urgent), 4 green (standard), 5 blue
(non-urgent) - each with a reassessment target in minutes (see
``results_triage.REASSESSMENT_TARGET_MINUTES``). An assessment may
sit undispositioned while the animal waits; the disposition, once
set, is final and stamped. Vitals are validated against the shared
species-agnostic bounds and presented with derived red-flag warnings
when the snapshot reads sicker than the category, but a mismatch is
never a refusal: the assessor may know what the snapshot does not
say.

A deceased animal refuses new triage, with one honest exception:
recording that it was dead on arrival. That path either creates the
``dead_on_arrival`` death record in the same transaction (the animal
was alive on the books until it reached the door) or links the
existing death record when it already says ``dead_on_arrival``; a
death recorded as any other manner cannot be relabelled by triage.
An ``admit`` disposition may link the hospitalisation admission it
led to - same animal, same branch, still open, admitted no earlier
than the assessment.
"""

from __future__ import annotations

from decimal import Decimal

from vetora.branches import resolve_branch
from vetora.common import audit_now, insert_row, now_iso, result_getter
from vetora.death import insert_death_record
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.registry import get_animal, require_active_staff
from vetora.results_triage import TriageAssessment, assessment_from_row
from vetora.store import Store
from vetora.validation import (
    MENTATIONS,
    instant_or_now,
    optional_text,
    parse_decimal,
    parse_temperature_tenths,
    require_actor,
    require_bounded_int,
    require_choice,
    require_text,
    require_vitals,
)

MUCOUS_MEMBRANES = ("pink", "pale", "cyanotic", "icteric", "injected", "muddy")
DISPOSITIONS = (
    "admit",
    "treat_and_discharge",
    "refer",
    "euthanasia_discussed",
    "dead_on_arrival",
)
# A disposition set after the assessment: dead on arrival is a fact
# about the door, so it can only be recorded at assessment time.
LATER_DISPOSITIONS = DISPOSITIONS[:-1]

ASSESSMENT_SELECT = (
    "SELECT t.id, t.animal_id, a.name AS animal_name, a.species,"
    " a.owner_id, o.full_name AS owner_name, o.email AS owner_email,"
    " t.branch_id, b.code AS branch_code, t.assessed_by,"
    " s.full_name AS assessed_by_name, t.assessed_at,"
    " t.presenting_complaint, t.category, t.heart_rate,"
    " t.respiratory_rate, t.temperature_tenths, t.mucous_membrane,"
    " t.crt_tenths, t.pain_score, t.mentation, t.disposition,"
    " t.disposition_at, t.admission_id, t.death_record_id, t.notes,"
    " t.created_by, t.created_at"
    " FROM triage_assessments t JOIN animals a ON a.id = t.animal_id"
    " JOIN owners o ON o.id = a.owner_id JOIN branches b ON b.id = t.branch_id"
    " JOIN staff s ON s.id = t.assessed_by"
)


def _crt_tenths(value: str | None) -> int | None:
    if value is None:
        return None
    seconds: Decimal = parse_decimal(value, field="crt seconds", max_places=1)
    tenths = int(seconds * 10)
    if not 1 <= tenths <= 100:
        raise ValidationError(f"crt seconds must be between 0.1 and 10.0, got {value}")
    return tenths


def check_admission_link(
    store: Store, admission_id: int, *, animal_id: int, branch_id: int, assessed_at: str
) -> None:
    row = store.connection.execute(
        "SELECT a.animal_id, a.status, a.admitted_at, c.branch_id"
        " FROM admissions a JOIN ward_cages c ON c.id = a.cage_id WHERE a.id = ?",
        (admission_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"admission {admission_id} does not exist")
    if int(row["animal_id"]) != animal_id:
        raise ValidationError(f"admission {admission_id} is for a different animal")
    if int(row["branch_id"]) != branch_id:
        raise ValidationError(f"admission {admission_id} is at a different branch")
    if row["status"] not in ("admitted", "stable", "critical"):
        raise InvalidStateError(
            f"admission {admission_id} is {row['status']}; triage links an"
            " admission still in the ward"
        )
    if str(row["admitted_at"]) < assessed_at:
        raise ValidationError("admission must not predate the triage assessment")


def assess_triage(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    assessed_by: int,
    presenting_complaint: str,
    category: int,
    branch: str | int | None = None,
    assessed_at: str | None = None,
    heart_rate: int | None = None,
    respiratory_rate: int | None = None,
    temperature_c: str | None = None,
    mucous_membrane: str | None = None,
    crt_seconds: str | None = None,
    pain_score: int | None = None,
    mentation: str | None = None,
    disposition: str | None = None,
    admission_id: int | None = None,
    cause: str | None = None,
    notes: str | None = None,
) -> TriageAssessment:
    actor = require_actor(actor)
    require_bounded_int(category, field="category", minimum=1, maximum=5)
    require_choice(disposition, DISPOSITIONS, field="disposition")
    require_choice(mucous_membrane, MUCOUS_MEMBRANES, field="mucous membrane")
    require_choice(mentation, MENTATIONS, field="mentation")
    require_vitals(
        {
            "heart_rate": heart_rate,
            "respiratory_rate": respiratory_rate,
            "pain_score": pain_score,
        }
    )
    tenths = parse_temperature_tenths(temperature_c) if temperature_c is not None else None
    crt = _crt_tenths(crt_seconds)
    complaint = require_text(presenting_complaint, field="presenting complaint", max_length=500)
    clean_notes = optional_text(notes, field="notes", max_length=1000)
    clean_cause = optional_text(cause, field="cause", max_length=500)
    if clean_cause is not None and disposition != "dead_on_arrival":
        raise ValidationError("a cause is recorded only for a dead-on-arrival assessment")
    if admission_id is not None and disposition != "admit":
        raise ValidationError("only an admit disposition links an admission")
    snapshot = (heart_rate, respiratory_rate, tenths, mucous_membrane, crt, pain_score, mentation)
    if disposition == "dead_on_arrival":
        if category != 1:
            raise ValidationError("a dead-on-arrival assessment is category 1 (red)")
        if any(value is not None for value in snapshot):
            raise ValidationError("a dead-on-arrival assessment records no vitals snapshot")
    stamp = instant_or_now(assessed_at, field="assessed at")
    if stamp > now_iso():
        raise ValidationError("assessed at must not be in the future")
    with store.transaction():
        animal = get_animal(store, animal_id)
        assessor = require_active_staff(store, assessed_by)
        site = resolve_branch(
            store, branch if branch is not None else assessor["branch_id"], require_active=True
        )
        death_record_id: int | None = None
        if animal["deceased"]:
            death_record_id = _link_existing_doa(store, animal_id, disposition)
        elif disposition == "dead_on_arrival":
            death_record_id = insert_death_record(
                store,
                actor=actor,
                animal_id=animal_id,
                owner_id=animal["owner_id"],
                branch_id=site["id"],
                manner="dead_on_arrival",
                died_at=stamp,
                recorded_by=assessed_by,
                cause=clean_cause,
                notes=clean_notes,
            )
        if admission_id is not None:
            check_admission_link(
                store,
                admission_id,
                animal_id=animal_id,
                branch_id=site["id"],
                assessed_at=stamp,
            )
        assessment_id = insert_row(
            store,
            "INSERT INTO triage_assessments (animal_id, branch_id, assessed_by,"
            " assessed_at, presenting_complaint, category, heart_rate,"
            " respiratory_rate, temperature_tenths, mucous_membrane, crt_tenths,"
            " pain_score, mentation, disposition, disposition_at, admission_id,"
            " death_record_id, notes, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                animal_id,
                site["id"],
                assessed_by,
                stamp,
                complaint,
                category,
                heart_rate,
                respiratory_rate,
                tenths,
                mucous_membrane,
                crt,
                pain_score,
                mentation,
                disposition,
                stamp if disposition is not None else None,
                admission_id,
                death_record_id,
                clean_notes,
                actor,
                now_iso(),
            ),
        )
        audit_now(
            store, actor, "assess", "triage_assessment", assessment_id, f"category {category}"
        )
    return get_assessment(store, assessment_id)


def _link_existing_doa(store: Store, animal_id: int, disposition: str | None) -> int:
    """The deceased-animal exception: link a dead-on-arrival record.

    Any other triage for a deceased animal refuses, and a death
    recorded as another manner cannot be relabelled dead on arrival
    by a triage assessment written afterwards.
    """
    row = store.connection.execute(
        "SELECT id, manner, died_at FROM death_records WHERE animal_id = ?",
        (animal_id,),
    ).fetchone()
    if disposition != "dead_on_arrival":
        raise InvalidStateError(
            f"animal {animal_id} is deceased ({row['manner']} death recorded"
            f" {row['died_at']}); no new triage assessment can be recorded"
            " except dead on arrival"
        )
    if row["manner"] != "dead_on_arrival":
        raise InvalidStateError(
            f"animal {animal_id} already has a {row['manner']} death record;"
            " triage cannot relabel it dead on arrival"
        )
    linked = store.connection.execute(
        "SELECT id FROM triage_assessments WHERE death_record_id = ?", (row["id"],)
    ).fetchone()
    if linked is not None:
        raise InvalidStateError(
            f"death record {row['id']} already has triage assessment {linked['id']}"
        )
    return int(row["id"])


get_assessment = result_getter(
    ASSESSMENT_SELECT, "t", "triage assessment", assessment_from_row, id_field="assessment id"
)
