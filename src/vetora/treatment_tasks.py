"""Inpatient treatment sheets: scheduled ward tasks per admission.

A task is one line of the sheet - medication, feeding, a walk,
wound care, physio or other work - scheduled for a role while the
animal is in the ward. A recurring task names its interval and
how many occurrences to generate; the series lands as individual
rows in the one transaction, capped, so each occurrence is then
done, missed or skipped on its own record. Completion is only
inside its window: never before the scheduled instant (that
would chart work before it was due), late completion flagged in
the result; skipping requires the reason. The overdue list and
the per-role ward workload (zero rows included) are the sheet's
reports, aggregated in SQL.
"""

from __future__ import annotations

import json
from datetime import timedelta

from vetora.branches import branch_filter_id
from vetora.common import (
    audit_now,
    fetch_filtered,
    fetch_limited,
    fetch_results,
    insert_row,
    mutating,
    now_iso,
    result_getter,
)
from vetora.common_guards import audit_status
from vetora.common_summaries import count_columns, dimension_rows
from vetora.errors import InvalidStateError, ValidationError
from vetora.fluid_therapy import require_clinical_staff
from vetora.hospital import get_admission, require_open_admission
from vetora.registry import STAFF_ROLES, require_living_animal
from vetora.results_fluid import (
    TreatmentTask,
    WardWorkload,
    treatment_task_from_row,
    workload_from_row,
)
from vetora.store import Store
from vetora.validation import (
    format_instant,
    instant_or_now,
    parse_instant,
    past_instant_or_now,
    require_bounded_int,
    require_choice,
    require_text,
)

TASK_TYPES = ("medication", "feeding", "walk", "wound_care", "physio", "other")
TASK_STATUSES = ("pending", "done", "missed", "skipped")
MAX_INTERVAL_HOURS = 168
MAX_OCCURRENCES = 100

TASK_SELECT = (
    "SELECT t.id, t.admission_id, t.animal_id, an.name AS animal_name,"
    " c.branch_id, b.code AS branch_code, t.task_type, t.description,"
    " t.scheduled_at, t.interval_hours, t.assigned_role, t.status,"
    " t.done_by, s.full_name AS done_by_name, t.done_at, t.skip_reason,"
    " t.created_by, t.created_at FROM treatment_tasks t"
    " JOIN admissions a ON a.id = t.admission_id"
    " JOIN animals an ON an.id = t.animal_id"
    " JOIN ward_cages c ON c.id = a.cage_id"
    " JOIN branches b ON b.id = c.branch_id"
    " LEFT JOIN staff s ON s.id = t.done_by"
)

get_treatment_task = result_getter(TASK_SELECT, "t", "treatment task", treatment_task_from_row)


@mutating
def schedule_treatment_tasks(
    store: Store,
    *,
    actor: str,
    admission_id: int,
    task_type: str,
    description: str,
    scheduled_at: str,
    assigned_role: str = "nurse",
    interval_hours: int | None = None,
    occurrences: int = 1,
) -> list[TreatmentTask]:
    """One task, or a capped recurring series in one transaction."""
    require_choice(task_type, TASK_TYPES, field="task type", include_value=False)
    require_choice(assigned_role, STAFF_ROLES, field="assigned role", include_value=False)
    clean = require_text(description, field="description", max_length=500)
    count = require_bounded_int(
        occurrences, field="occurrences", minimum=1, maximum=MAX_OCCURRENCES
    )
    interval = (
        require_bounded_int(
            interval_hours, field="interval hours", minimum=1, maximum=MAX_INTERVAL_HOURS
        )
        if interval_hours is not None
        else None
    )
    if count > 1 and interval is None:
        raise ValidationError("occurrences over 1 need an interval in hours")
    first = parse_instant(scheduled_at, field="scheduled at")
    admission = require_open_admission(store, admission_id)
    require_living_animal(store, admission["animal_id"], what="treatment task")
    if format_instant(first) < admission["admitted_at"]:
        raise ValidationError("scheduled at must not be before admission")
    created = now_iso()
    ids = [
        insert_row(
            store,
            "INSERT INTO treatment_tasks (admission_id, animal_id, task_type,"
            " description, scheduled_at, interval_hours, assigned_role,"
            " status, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
            (
                admission_id,
                admission["animal_id"],
                task_type,
                clean,
                format_instant(first + timedelta(hours=(interval or 0) * step)),
                interval,
                assigned_role,
                actor,
                created,
            ),
        )
        for step in range(count)
    ]
    audit_now(
        store,
        actor,
        "create",
        "treatment_task",
        ids[0],
        f"{task_type} x{count}: {clean[:60]}",
    )
    return _tasks_by_ids(store, ids)


def _tasks_by_ids(store: Store, ids: list[int]) -> list[TreatmentTask]:
    """The generated series read back in schedule order, one query."""
    return fetch_results(
        store,
        TASK_SELECT + " WHERE t.id IN (SELECT value FROM json_each(?))"  # noqa: S608
        " ORDER BY t.scheduled_at, t.id",
        (json.dumps(ids),),
        convert=treatment_task_from_row,
    )


def list_treatment_tasks(
    store: Store,
    *,
    admission_id: int,
    status: str | None = None,
    assigned_role: str | None = None,
    limit: int = 200,
) -> list[TreatmentTask]:
    require_choice(status, TASK_STATUSES, field="status", include_value=False)
    require_choice(assigned_role, STAFF_ROLES, field="assigned role", include_value=False)
    get_admission(store, admission_id)
    return fetch_filtered(
        store,
        TASK_SELECT,
        {
            "admission_id": ("t.admission_id = :admission_id", admission_id),
            "status": ("t.status = :status", status),
            "assigned_role": ("t.assigned_role = :assigned_role", assigned_role),
        },
        order="t.scheduled_at, t.id",
        convert=treatment_task_from_row,
        limit=limit,
    )


def overdue_treatment_tasks(
    store: Store,
    *,
    as_of: str | None = None,
    assigned_role: str | None = None,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[TreatmentTask]:
    """Pending tasks scheduled before the judged instant, oldest first."""
    require_choice(assigned_role, STAFF_ROLES, field="assigned role", include_value=False)
    judged = instant_or_now(as_of, field="as of")
    return fetch_limited(
        store,
        TASK_SELECT + " WHERE t.status = 'pending' AND t.scheduled_at < :as_of"
        " AND (:assigned_role IS NULL OR t.assigned_role = :assigned_role)"
        " AND (:branch_id IS NULL OR c.branch_id = :branch_id)"
        " ORDER BY t.scheduled_at, t.id",
        {
            "as_of": judged,
            "assigned_role": assigned_role,
            "branch_id": branch_filter_id(store, branch),
        },
        treatment_task_from_row,
        limit,
    )


@mutating
def resolve_treatment_task(
    store: Store,
    *,
    actor: str,
    task_id: int,
    new_status: str,
    done_by: int | None = None,
    at: str | None = None,
    reason: str | None = None,
) -> TreatmentTask:
    """Done (in window, by clinical staff), missed, or skipped."""
    require_choice(new_status, ("done", "missed", "skipped"), field="status", include_value=False)
    stamp = past_instant_or_now(at, field="at")
    clean_reason = (
        require_text(reason or "", field="skip reason", max_length=500)
        if new_status == "skipped"
        else None
    )
    if new_status != "skipped" and reason is not None:
        raise ValidationError("only a skipped task takes a reason")
    task = get_treatment_task(store, task_id)
    if task["status"] != "pending":
        raise InvalidStateError(f"treatment task {task_id} is already {task['status']}")
    if new_status == "done":
        if done_by is None:
            raise ValidationError("done by is required to complete a treatment task")
        if stamp < task["scheduled_at"]:
            raise ValidationError(
                "at must not be before the task is scheduled;"
                " work cannot be charted before it is due"
            )
        require_clinical_staff(store, done_by, work="treatment tasks")
    elif done_by is not None:
        raise ValidationError("done by only applies to a completed task")
    store.connection.execute(
        "UPDATE treatment_tasks SET status = ?, done_by = ?, done_at = ?,"
        " skip_reason = ? WHERE id = ?",
        (
            new_status,
            done_by if new_status == "done" else None,
            stamp if new_status == "done" else None,
            clean_reason,
            task_id,
        ),
    )
    audit_status(store, actor, "treatment_task", task_id, "pending", new_status)
    if clean_reason:
        audit_now(store, actor, "skip", "treatment_task", task_id, clean_reason)
    return get_treatment_task(store, task_id)


def ward_workload(
    store: Store, *, as_of: str | None = None, branch: str | int | None = None
) -> list[WardWorkload]:
    """Task counts per assigned role, zero rows included."""
    judged = instant_or_now(as_of, field="as of")
    counts = (
        count_columns(
            "t",
            "status",
            (
                ("pending", "pending"),
                ("done", "done"),
                ("missed", "missed"),
                ("skipped", "skipped"),
            ),
        )
        + " COALESCE(SUM(t.status = 'pending' AND t.scheduled_at < :as_of), 0)"
        "  AS overdue,"
        " MIN(CASE WHEN t.status = 'pending' THEN t.scheduled_at END)"
        "  AS next_scheduled_at"
    )
    return fetch_results(
        store,
        f"SELECT d.assigned_role AS assigned_role,{counts}"  # noqa: S608
        f" FROM ({dimension_rows(STAFF_ROLES, 'assigned_role')}) d"
        " LEFT JOIN treatment_tasks t ON t.assigned_role = d.assigned_role"
        " AND (:branch_id IS NULL OR t.admission_id IN"
        "  (SELECT a.id FROM admissions a JOIN ward_cages c"
        "   ON c.id = a.cage_id WHERE c.branch_id = :branch_id))"
        " GROUP BY d.assigned_role ORDER BY d.ord",
        {"as_of": judged, "branch_id": branch_filter_id(store, branch)},
        convert=workload_from_row,
    )
