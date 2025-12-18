"""General death records: every manner of death, one per animal.

The death record is what marks an animal deceased - derived on the
animal shape, never a stored status - whatever the manner:
``euthanasia`` (created atomically by ``vetora.end_of_life`` with its
consent record, never directly here), ``natural`` (died at home or
elsewhere), ``inpatient`` (died during an admission, which the record
links and closes), ``dead_on_arrival`` and ``unknown``. The owner is
snapshotted from the animal; the branch is where the death happened
or, for a death elsewhere, the branch that took responsibility for
recording it (the recorder's home branch by default). A death record
is terminal and immutable: there is no update or delete path, so a
mistake is corrected by audit-noted operational process outside the
record, never by rewriting it.

Recording a death also closes the animal's active critical-care
monitoring charts in the same transaction. Body care and
condolences hang off this record for every manner
(``vetora.body_care``, ``vetora.condolences``). Bookings made before
the death that still lie ahead are never auto-cancelled - cancelling
is an explicit operator act - so ``future_bookings`` lists them for
the operator (and the quality check flags them) instead; that
listing and the per-branch/manner summary live in
``vetora.end_of_life_reporting``.
"""

from __future__ import annotations

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import (
    audit_now,
    audit_status,
    fetch_limited,
    insert_or_conflict,
    now_iso,
    result_getter,
)
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.registry import get_animal, require_active_staff
from vetora.results_end_of_life import DeathRecord, death_from_row
from vetora.store import Store
from vetora.validation import (
    format_instant,
    optional_period_bounds,
    optional_text,
    parse_instant,
    require_actor,
    require_choice,
)

MANNERS = ("euthanasia", "natural", "inpatient", "dead_on_arrival", "unknown")

DEATH_SELECT = (
    "SELECT d.id, d.animal_id, a.name AS animal_name, a.species,"
    " d.owner_id, o.full_name AS owner_name, o.email AS owner_email,"
    " d.branch_id, b.code AS branch_code, d.manner, d.died_at,"
    " d.recorded_by, s.full_name AS recorded_by_name, d.cause, d.notes,"
    " d.euthanasia_record_id, d.admission_id, d.created_by, d.created_at"
    " FROM death_records d JOIN animals a ON a.id = d.animal_id"
    " JOIN owners o ON o.id = d.owner_id"
    " JOIN branches b ON b.id = d.branch_id"
    " JOIN staff s ON s.id = d.recorded_by"
)


def actual_stamp(value: str, *, field: str) -> str:
    """An instant that has already happened, formatted for storage."""
    stamp = format_instant(parse_instant(value, field=field))
    if stamp > now_iso():
        raise ValidationError(f"{field} must not be in the future")
    return stamp


def insert_death_record(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    owner_id: int,
    branch_id: int,
    manner: str,
    died_at: str,
    recorded_by: int,
    cause: str | None = None,
    notes: str | None = None,
    euthanasia_record_id: int | None = None,
    admission_id: int | None = None,
) -> int:
    """The one death insert, inside the caller's transaction.

    Euthanasia recording and the hospital deceased exit create their
    death record through here in the same transaction as their own
    write, so the two records can never disagree about the death.
    """
    death_id = insert_or_conflict(
        store,
        "INSERT INTO death_records (animal_id, owner_id, branch_id, manner,"
        " died_at, recorded_by, cause, notes, euthanasia_record_id,"
        " admission_id, created_by, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            animal_id,
            owner_id,
            branch_id,
            manner,
            died_at,
            recorded_by,
            cause,
            notes,
            euthanasia_record_id,
            admission_id,
            actor,
            now_iso(),
        ),
        conflict=f"animal {animal_id} already has a death record",
    )
    audit_now(store, actor, "record", "death_record", death_id, manner)
    # Monitoring ends at the death: active charts started no later
    # than it close in the same transaction, so no chart is left
    # demanding observations of a deceased animal. A chart started
    # after a backdated death is left for the quality registry.
    charts = store.connection.execute(
        "SELECT id FROM monitoring_charts WHERE animal_id = ?"
        " AND status = 'active' AND started_at <= ? ORDER BY id",
        (animal_id, died_at),
    ).fetchall()
    for chart in charts:
        store.connection.execute(
            "UPDATE monitoring_charts SET status = 'closed', closed_by = ?,"
            " closed_at = ?, close_reason = 'animal deceased' WHERE id = ?",
            (recorded_by, died_at, chart["id"]),
        )
        audit_now(store, actor, "close", "monitoring_chart", int(chart["id"]), "animal deceased")
    return death_id


def _admission_for_death(store: Store, admission_id: int, animal_id: int, died_at: str) -> int:
    """Validate the linked admission; return its branch id."""
    row = store.connection.execute(
        "SELECT a.animal_id, a.status, a.admitted_at, c.branch_id"
        " FROM admissions a JOIN ward_cages c ON c.id = a.cage_id WHERE a.id = ?",
        (admission_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"admission {admission_id} does not exist")
    if int(row["animal_id"]) != animal_id:
        raise ValidationError(f"admission {admission_id} is for a different animal")
    if row["status"] not in ("admitted", "stable", "critical"):
        raise InvalidStateError(
            f"admission {admission_id} is {row['status']}; an inpatient death"
            " links an admission still in the ward"
        )
    if died_at < str(row["admitted_at"]):
        raise ValidationError("died at must not be before admission")
    return int(row["branch_id"])


def record_death(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    manner: str,
    died_at: str,
    recorded_by: int,
    branch: str | int | None = None,
    cause: str | None = None,
    notes: str | None = None,
    admission_id: int | None = None,
) -> DeathRecord:
    actor = require_actor(actor)
    require_choice(manner, MANNERS, field="manner")
    if manner == "euthanasia":
        raise ValidationError(
            "a euthanasia death is recorded with 'euthanasia record', which"
            " creates the linked death record in the same transaction"
        )
    if manner == "inpatient" and admission_id is None:
        raise ValidationError("an inpatient death requires --admission-id")
    if manner != "inpatient" and admission_id is not None:
        raise ValidationError("only an inpatient death links an admission")
    clean_cause = optional_text(cause, field="cause", max_length=500)
    clean_notes = optional_text(notes, field="notes", max_length=1000)
    stamp = actual_stamp(died_at, field="died at")
    with store.transaction():
        animal = get_animal(store, animal_id)
        recorder = require_active_staff(store, recorded_by)
        admission_branch = (
            _admission_for_death(store, admission_id, animal_id, stamp)
            if admission_id is not None
            else None
        )
        default_branch = admission_branch if admission_branch is not None else recorder["branch_id"]
        site = resolve_branch(
            store, branch if branch is not None else default_branch, require_active=True
        )
        death_id = insert_death_record(
            store,
            actor=actor,
            animal_id=animal_id,
            owner_id=animal["owner_id"],
            branch_id=site["id"],
            manner=manner,
            died_at=stamp,
            recorded_by=recorded_by,
            cause=clean_cause,
            notes=clean_notes,
            admission_id=admission_id,
        )
        if admission_id is not None:
            # The linked admission ends at the death, in the same
            # transaction, exactly as the hospital deceased exit does.
            status_row = store.connection.execute(
                "SELECT status FROM admissions WHERE id = ?", (admission_id,)
            ).fetchone()
            store.connection.execute(
                "UPDATE admissions SET status = 'deceased', discharged_at = ?,"
                " outcome_reason = ? WHERE id = ?",
                (stamp, clean_cause or clean_notes or "inpatient death", admission_id),
            )
            audit_status(store, actor, "admission", admission_id, str(status_row[0]), "deceased")
    return get_death_record(store, death_id)


get_death_record = result_getter(
    DEATH_SELECT, "d", "death record", death_from_row, id_field="record id"
)


def list_death_records(
    store: Store,
    *,
    animal_id: int | None = None,
    owner_id: int | None = None,
    branch: str | int | None = None,
    manner: str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    limit: int = 200,
) -> list[DeathRecord]:
    require_choice(manner, MANNERS, field="manner")
    if animal_id is not None:
        get_animal(store, animal_id)
    branch_id = branch_filter_id(store, branch)
    start, end = optional_period_bounds(from_date, to_date)
    return fetch_limited(
        store,
        DEATH_SELECT + " WHERE (:animal IS NULL OR d.animal_id = :animal)"
        " AND (:owner IS NULL OR d.owner_id = :owner)"
        " AND (:branch IS NULL OR d.branch_id = :branch)"
        " AND (:manner IS NULL OR d.manner = :manner)"
        " AND (:start IS NULL OR (d.died_at >= :start AND d.died_at < :end))"
        " ORDER BY d.died_at, d.id",
        {
            "animal": animal_id,
            "owner": owner_id,
            "branch": branch_id,
            "manner": manner,
            "start": start,
            "end": end,
        },
        death_from_row,
        limit,
    )
