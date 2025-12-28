"""End-of-life care: euthanasia, with its consent record.

Recording a euthanasia requires the client's consent already on
record - a reference, who recorded it and when, at or before the
act - an active attending veterinarian and, when named, an active
staff witness other than the attending vet. The same transaction
creates the general death record (manner ``euthanasia``, linked to
this record; see ``vetora.death``), so from that moment the animal
is deceased everywhere (derived, never a stored status) and the
shared booking guard refuses new care. One record per animal: a
second - or a euthanasia after another manner of death was already
recorded - refuses as a conflict and rolls both writes back. The
owner is snapshotted from the animal and the branch defaults to the
attending vet's home branch. Performed, consent and condolence
stamps are actuals, so none may lie in the future.

Condolence communications live in ``vetora.condolences``, body-care
arrangements in ``vetora.body_care`` and the summaries in
``vetora.end_of_life_reporting``.
"""

from __future__ import annotations

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import (
    audit_now,
    fetch_limited,
    insert_or_conflict,
    now_iso,
    result_getter,
)
from vetora.death import insert_death_record
from vetora.errors import ValidationError
from vetora.registry import (
    get_animal,
    require_active_staff,
    require_active_veterinarian,
)
from vetora.results_end_of_life import EuthanasiaRecord, euthanasia_from_row
from vetora.store import Store
from vetora.validation import (
    actual_instant,
    optional_text,
    require_actor,
    require_choice,
    require_text,
)

REASON_CATEGORIES = (
    "terminal_illness",
    "chronic_pain",
    "behavioural",
    "age_related",
    "trauma",
    "quality_of_life",
    "other",
)

EUTHANASIA_SELECT = (
    "SELECT e.id, e.animal_id, a.name AS animal_name, a.species,"
    " e.owner_id, o.full_name AS owner_name, o.email AS owner_email,"
    " e.branch_id, b.code AS branch_code, e.attending_staff_id,"
    " s.full_name AS attending_name, e.consent_reference,"
    " e.consent_recorded_by, cs.full_name AS consent_recorded_by_name,"
    " e.consent_at, e.performed_at, e.reason_category, e.reason_notes,"
    " e.method_notes, e.witness_staff_id, ws.full_name AS witness_name,"
    " e.owner_present, e.created_by, e.created_at"
    " FROM euthanasia_records e JOIN animals a ON a.id = e.animal_id"
    " JOIN owners o ON o.id = e.owner_id"
    " JOIN branches b ON b.id = e.branch_id"
    " JOIN staff s ON s.id = e.attending_staff_id"
    " JOIN staff cs ON cs.id = e.consent_recorded_by"
    " LEFT JOIN staff ws ON ws.id = e.witness_staff_id"
)


def record_euthanasia(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    attending_staff_id: int,
    consent_reference: str,
    consent_recorded_by: int,
    consent_at: str,
    performed_at: str,
    reason_category: str,
    branch: str | int | None = None,
    reason_notes: str | None = None,
    method_notes: str | None = None,
    witness_staff_id: int | None = None,
    owner_present: bool = False,
) -> EuthanasiaRecord:
    actor = require_actor(actor)
    clean_reference = require_text(consent_reference, field="consent reference", max_length=120)
    require_choice(reason_category, REASON_CATEGORIES, field="reason category")
    clean_reason_notes = optional_text(reason_notes, field="reason notes", max_length=1000)
    clean_method_notes = optional_text(method_notes, field="method notes", max_length=1000)
    consent_stamp = actual_instant(consent_at, field="consent at")
    performed_stamp = actual_instant(performed_at, field="performed at")
    if consent_stamp > performed_stamp:
        raise ValidationError("client consent must be recorded at or before the euthanasia")
    if witness_staff_id is not None and witness_staff_id == attending_staff_id:
        raise ValidationError("the witness must differ from the attending veterinarian")
    with store.transaction():
        animal = get_animal(store, animal_id)
        attending = require_active_veterinarian(store, attending_staff_id)
        require_active_staff(store, consent_recorded_by)
        if witness_staff_id is not None:
            require_active_staff(store, witness_staff_id)
        site = resolve_branch(
            store, branch if branch is not None else attending["branch_id"], require_active=True
        )
        record_id = insert_or_conflict(
            store,
            "INSERT INTO euthanasia_records (animal_id, owner_id, branch_id,"
            " attending_staff_id, consent_reference, consent_recorded_by,"
            " consent_at, performed_at, reason_category, reason_notes,"
            " method_notes, witness_staff_id, owner_present, created_by,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                animal_id,
                animal["owner_id"],
                site["id"],
                attending_staff_id,
                clean_reference,
                consent_recorded_by,
                consent_stamp,
                performed_stamp,
                reason_category,
                clean_reason_notes,
                clean_method_notes,
                witness_staff_id,
                1 if owner_present else 0,
                actor,
                now_iso(),
            ),
            conflict=f"animal {animal_id} already has a euthanasia record",
        )
        insert_death_record(
            store,
            actor=actor,
            animal_id=animal_id,
            owner_id=animal["owner_id"],
            branch_id=site["id"],
            manner="euthanasia",
            died_at=performed_stamp,
            recorded_by=attending_staff_id,
            cause=reason_category,
            notes=clean_reason_notes,
            euthanasia_record_id=record_id,
        )
        audit_now(store, actor, "record", "euthanasia_record", record_id, reason_category)
    return get_euthanasia_record(store, record_id)


get_euthanasia_record = result_getter(
    EUTHANASIA_SELECT, "e", "euthanasia record", euthanasia_from_row, id_field="record id"
)


def list_euthanasia_records(
    store: Store,
    *,
    animal_id: int | None = None,
    owner_id: int | None = None,
    branch: str | int | None = None,
    reason_category: str | None = None,
    limit: int = 200,
) -> list[EuthanasiaRecord]:
    require_choice(reason_category, REASON_CATEGORIES, field="reason category")
    if animal_id is not None:
        get_animal(store, animal_id)
    branch_id = branch_filter_id(store, branch)
    return fetch_limited(
        store,
        EUTHANASIA_SELECT + " WHERE (:animal IS NULL OR e.animal_id = :animal)"
        " AND (:owner IS NULL OR e.owner_id = :owner)"
        " AND (:branch IS NULL OR e.branch_id = :branch)"
        " AND (:category IS NULL OR e.reason_category = :category)"
        " ORDER BY e.performed_at, e.id",
        {
            "animal": animal_id,
            "owner": owner_id,
            "branch": branch_id,
            "category": reason_category,
        },
        euthanasia_from_row,
        limit,
    )
