"""Critical-care monitoring charts and their observations.

A chart watches one animal at one branch - linked to the admission
it belongs to when there is one, in which case animal and branch are
the admission's and at most one chart per admission is active - at a
fixed interval in minutes. Observations are recorded only while the
chart is active, inside its window and never in the future, by an
active staff member, with at least one clinical field charted and
blood pressure as a pair. A chart linked to an admission that has
left the ward, or to an animal since deceased, refuses new
observations until it is closed with a reason; recording a death
closes the animal's active charts in the same transaction (see
``vetora.death``). Observations live in ``vetora.critical_care_observations``; trend,
deterioration and overdue reporting in ``vetora.critical_care_reporting``.
"""

from __future__ import annotations

from typing import cast

from vetora.branches import branch_filter_id, resolve_branch
from vetora.common import audit_now, fetch_limited, insert_or_conflict, now_iso, result_getter
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.registry import get_animal, require_active_staff, require_living_animal
from vetora.results_triage import MonitoringChart, chart_from_row
from vetora.store import Store
from vetora.validation import (
    format_instant,
    instant_or_now,
    optional_text,
    parse_instant,
    require_actor,
    require_bounded_int,
    require_choice,
    require_text,
)

CHART_STATUSES = ("active", "closed")
MIN_INTERVAL_MINUTES = 5
MAX_INTERVAL_MINUTES = 1440

CHART_SELECT = (
    "SELECT c.id, c.animal_id, a.name AS animal_name, a.species,"
    " a.owner_id, o.full_name AS owner_name, o.email AS owner_email,"
    " c.branch_id, b.code AS branch_code, c.admission_id,"
    " c.started_by, s.full_name AS started_by_name, c.started_at,"
    " c.interval_minutes, c.status, c.closed_by,"
    " cb.full_name AS closed_by_name, c.closed_at, c.close_reason,"
    " c.notes, c.created_by, c.created_at,"
    " (SELECT COUNT(*) FROM monitoring_observations m WHERE m.chart_id = c.id)"
    " AS observation_count,"
    " (SELECT MAX(m.observed_at) FROM monitoring_observations m"
    "  WHERE m.chart_id = c.id) AS last_observed_at,"
    " CASE WHEN c.status = 'active' THEN strftime('%Y-%m-%dT%H:%M:%SZ',"
    "  COALESCE((SELECT MAX(m.observed_at) FROM monitoring_observations m"
    "            WHERE m.chart_id = c.id), c.started_at),"
    "  '+' || c.interval_minutes || ' minutes') END AS next_due_at"
    " FROM monitoring_charts c JOIN animals a ON a.id = c.animal_id"
    " JOIN owners o ON o.id = a.owner_id JOIN branches b ON b.id = c.branch_id"
    " JOIN staff s ON s.id = c.started_by"
    " LEFT JOIN staff cb ON cb.id = c.closed_by"
)


def admission_row(store: Store, admission_id: int) -> dict[str, object]:
    row = store.connection.execute(
        "SELECT a.animal_id, a.status, a.admitted_at, c.branch_id"
        " FROM admissions a JOIN ward_cages c ON c.id = a.cage_id WHERE a.id = ?",
        (admission_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"admission {admission_id} does not exist")
    return dict(row)


def start_chart(
    store: Store,
    *,
    actor: str,
    started_by: int,
    interval_minutes: int,
    animal_id: int | None = None,
    admission_id: int | None = None,
    branch: str | int | None = None,
    started_at: str | None = None,
    notes: str | None = None,
) -> MonitoringChart:
    actor = require_actor(actor)
    require_bounded_int(
        interval_minutes,
        field="interval minutes",
        minimum=MIN_INTERVAL_MINUTES,
        maximum=MAX_INTERVAL_MINUTES,
    )
    if animal_id is None and admission_id is None:
        raise ValidationError("a monitoring chart needs an animal or an admission")
    clean_notes = optional_text(notes, field="notes", max_length=1000)
    stamp = instant_or_now(started_at, field="started at")
    if stamp > now_iso():
        raise ValidationError("started at must not be in the future")
    with store.transaction():
        starter = require_active_staff(store, started_by)
        admission = admission_row(store, admission_id) if admission_id is not None else None
        if admission is not None:
            if admission["status"] not in ("admitted", "stable", "critical"):
                raise InvalidStateError(
                    f"admission {admission_id} is {admission['status']} and"
                    " no longer in the ward"
                )
            if stamp < str(admission["admitted_at"]):
                raise ValidationError("started at must not be before admission")
            if animal_id is not None and animal_id != int(str(admission["animal_id"])):
                raise ValidationError(f"admission {admission_id} is for a different animal")
            animal_id = int(str(admission["animal_id"]))
            default_branch: str | int = int(str(admission["branch_id"]))
        else:
            default_branch = starter["branch_id"]
        # An animal or an admission was required above, and an
        # admission supplies its animal, so this is always set.
        resolved_animal_id = cast(int, animal_id)
        get_animal(store, resolved_animal_id)
        require_living_animal(store, resolved_animal_id, what="monitoring chart")
        site = resolve_branch(
            store, branch if branch is not None else default_branch, require_active=True
        )
        if admission is not None and site["id"] != int(str(admission["branch_id"])):
            raise ValidationError(f"admission {admission_id} is at a different branch")
        chart_id = insert_or_conflict(
            store,
            "INSERT INTO monitoring_charts (animal_id, branch_id, admission_id,"
            " started_by, started_at, interval_minutes, status, notes,"
            " created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)",
            (
                resolved_animal_id,
                site["id"],
                admission_id,
                started_by,
                stamp,
                interval_minutes,
                clean_notes,
                actor,
                now_iso(),
            ),
            conflict=f"admission {admission_id} already has an active monitoring chart",
        )
        audit_now(store, actor, "start", "monitoring_chart", chart_id, f"every {interval_minutes}m")
    return get_chart(store, chart_id)


get_chart = result_getter(
    CHART_SELECT, "c", "monitoring chart", chart_from_row, id_field="chart id"
)


def list_charts(
    store: Store,
    *,
    animal_id: int | None = None,
    admission_id: int | None = None,
    branch: str | int | None = None,
    status: str | None = None,
    limit: int = 200,
) -> list[MonitoringChart]:
    require_choice(status, CHART_STATUSES, field="status")
    if animal_id is not None:
        get_animal(store, animal_id)
    if admission_id is not None:
        admission_row(store, admission_id)
    branch_id = branch_filter_id(store, branch)
    return fetch_limited(
        store,
        CHART_SELECT + " WHERE (:animal IS NULL OR c.animal_id = :animal)"
        " AND (:admission IS NULL OR c.admission_id = :admission)"
        " AND (:branch IS NULL OR c.branch_id = :branch)"
        " AND (:status IS NULL OR c.status = :status)"
        " ORDER BY CASE c.status WHEN 'active' THEN 0 ELSE 1 END,"
        " c.started_at, c.id",
        {
            "animal": animal_id,
            "admission": admission_id,
            "branch": branch_id,
            "status": status,
        },
        chart_from_row,
        limit,
    )


def close_chart(
    store: Store,
    *,
    actor: str,
    chart_id: int,
    closed_by: int,
    reason: str,
    closed_at: str | None = None,
) -> MonitoringChart:
    actor = require_actor(actor)
    clean_reason = require_text(reason, field="close reason", max_length=500)
    stamp = (
        format_instant(parse_instant(closed_at, field="closed at"))
        if closed_at is not None
        else now_iso()
    )
    if stamp > now_iso():
        raise ValidationError("closed at must not be in the future")
    with store.transaction():
        chart = get_chart(store, chart_id)
        if chart["status"] != "active":
            raise InvalidStateError(f"monitoring chart {chart_id} is already closed")
        if stamp < chart["started_at"]:
            raise ValidationError("closed at must not be before the chart started")
        require_active_staff(store, closed_by)
        store.connection.execute(
            "UPDATE monitoring_charts SET status = 'closed', closed_by = ?,"
            " closed_at = ?, close_reason = ? WHERE id = ?",
            (closed_by, stamp, clean_reason, chart_id),
        )
        audit_now(store, actor, "close", "monitoring_chart", chart_id, clean_reason)
    return get_chart(store, chart_id)
