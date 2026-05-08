"""Helpers shared by every domain module, kept in exactly one place."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, TypeVar, cast

from vetora.errors import ConflictError, InvalidStateError, NotFoundError, ValidationError
from vetora.store import Store
from vetora.validation import (
    format_decimal,
    format_instant,
    overdue_days,
    parse_as_of,
    require_actor,
    require_limit,
    require_positive_id,
)


@contextmanager
def mutation(store: Store, actor: str) -> Iterator[str]:
    """One write: the actor validated, then the transaction.

    Every mutating domain function opens with this instead of
    hand-rolling the ``require_actor`` + ``store.transaction``
    pair: the actor is cleaned first (so a bad actor fails before
    any other validation or write), the validation and reads that
    precede the write run inside the transaction, and the cleaned
    actor is what audit rows record. Nested mutations join the
    outer transaction, exactly as nested transactions did.
    """
    cleaned = require_actor(actor)
    with store.transaction():
        yield cleaned


def now_iso() -> str:
    return format_instant(datetime.now(timezone.utc))


def row_dict(row: sqlite3.Row) -> dict[str, Any]:
    return dict(row)


def insert_row(store: Store, sql: str, params: tuple[Any, ...]) -> int:
    """Insert one row and return its id; the plain-insert shape.

    Every creator that cannot clash on a uniqueness rule ends with
    this instead of hand-rolling the cursor/lastrowid pair.
    """
    cursor = store.connection.execute(sql, params)
    return int(cursor.lastrowid or 0)


def insert_or_conflict(store: Store, sql: str, params: tuple[Any, ...], *, conflict: str) -> int:
    """Insert one row, translating a uniqueness clash into a typed conflict."""
    try:
        return insert_row(store, sql, params)
    except sqlite3.IntegrityError as exc:
        raise ConflictError(conflict) from exc


# The active/paused/completed/cancelled machine wellness enrolments
# and training plans share: either open state completes or cancels,
# and both closed states are final.
PAUSABLE_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "active": ("paused", "completed", "cancelled"),
    "paused": ("active", "completed", "cancelled"),
    "completed": (),
    "cancelled": (),
}


def require_transition(
    transitions: dict[str, tuple[str, ...]], label: str, current: str, new_status: str
) -> None:
    """Refuse a status move the state machine does not allow.

    The one guard behind every ``change_*_status``: the message names
    the record, its current status, and what it may become instead.
    """
    allowed = transitions[current]
    if new_status not in allowed:
        raise InvalidStateError(
            f"{label} is {current} and cannot become {new_status}"
            + (f"; allowed: {', '.join(allowed)}" if allowed else "; it is final")
        )


def require_consent_move(label: str, current: str | None, new_status: str) -> None:
    """Refuse a consent move the granted/declined/revoked machine forbids.

    The one guard behind communication consent and tele-consult
    consent: re-recording the held position refuses, only a granted
    consent can be revoked, and a granted consent is withdrawn by
    revoking it rather than declining after the fact. ``label`` names
    the consent ("owner 3 marketing", "tele consult 2 treatment") so
    each domain's message stays its own.
    """
    if new_status == current:
        raise InvalidStateError(f"{label} consent is already {new_status}")
    if new_status == "revoked" and current != "granted":
        raise InvalidStateError(
            f"{label} consent is {current or 'not recorded'};"
            " only a granted consent can be revoked"
        )
    if new_status == "declined" and current == "granted":
        raise InvalidStateError(
            f"{label} consent is granted;" " revoke it rather than declining after the fact"
        )


def audit_status(
    store: Store, actor: str, entity: str, entity_id: int, current: str, new_status: str
) -> None:
    """The audit entry every status transition writes, in one place."""
    store.audit(actor, "status", entity, entity_id, f"{current} -> {new_status}", now_iso())


def apply_transition(
    store: Store,
    *,
    actor: str,
    entity: str,
    record_id: int,
    label: str,
    current: str,
    transitions: dict[str, tuple[str, ...]],
    new_status: str,
    update_sql: str,
    update_params: tuple[Any, ...],
) -> None:
    """Guard, write and audit one status move, in one place.

    The require-transition, UPDATE, audit-status sequence the plain
    status movers (care plans, wellness enrolments) each repeated;
    movers with stamps or side effects keep their own sequence.
    ``update_sql`` is a closed literal from the caller, never input.
    """
    require_transition(transitions, label, current, new_status)
    store.connection.execute(update_sql, update_params)
    audit_status(store, actor, entity, record_id, current, new_status)


def fetch_row(store: Store, sql: str, params: tuple[Any, ...] = (), *, missing: str) -> sqlite3.Row:
    """One row or a typed not-found naming what was looked up."""
    row: sqlite3.Row | None = store.connection.execute(sql, params).fetchone()
    if row is None:
        raise NotFoundError(missing)
    return row


def fetch_dict(
    store: Store, sql: str, params: tuple[Any, ...] = (), *, missing: str
) -> dict[str, Any]:
    """One row as a dict, or a typed not-found; the getter shape."""
    return row_dict(fetch_row(store, sql, params, missing=missing))


def fetch_dicts(
    store: Store, sql: str, params: tuple[Any, ...] | dict[str, Any] = ()
) -> list[dict[str, Any]]:
    """All rows of a query as dicts, for the list functions."""
    return [row_dict(row) for row in store.connection.execute(sql, params).fetchall()]


def bool_fields(row: sqlite3.Row | dict[str, Any], *fields: str) -> dict[str, Any]:
    """A row dict with its 0/1 columns presented as booleans."""
    result = dict(row) if isinstance(row, dict) else row_dict(row)
    for field in fields:
        result[field] = bool(result[field])
    return result


def refuse_overweight(
    *, animal_id: int, weight_grams: int | None, limit: int | None, kind: str, name: str
) -> None:
    """The kennel/area weight-limit guard, in one place.

    A place with a limit refuses an animal with no recorded weight
    just as firmly as one over the limit: unknown is not under.
    """
    if limit is None:
        return
    if weight_grams is None:
        raise ValidationError(
            f"{kind} {name} has a weight limit but animal {animal_id} has no recorded weight"
        )
    if weight_grams > limit:
        raise ValidationError(
            f"animal weighs {weight_grams}g, over {kind} {name} limit of {limit}g"
        )


def require_same_animal(record: Any, animal_id: int, *, label: str) -> None:
    """Refuse a linked record (visit, chart, case...) of another animal.

    The cross-animal guard every domain applies when a caller links
    two records: the link is only meaningful within one animal's
    record, so a mismatch is a validation error naming the link.
    """
    if int(record["animal_id"]) != animal_id:
        raise ValidationError(f"{label} is for a different animal")


def audit_now(
    store: Store, actor: str, action: str, entity: str, entity_id: int, detail: str
) -> None:
    """One audit entry stamped now; the call every mutation writes."""
    store.audit(actor, action, entity, entity_id, detail, now_iso())


def insert_audited(
    store: Store,
    sql: str,
    params: tuple[Any, ...],
    *,
    actor: str,
    action: str,
    entity: str,
    detail: str,
    conflict: str | None = None,
) -> int:
    """Insert one row and audit its creation, in one place.

    The insert-then-audit pair every plain creator ends with, inside
    the caller's transaction so the record and its audit entry commit
    together; ``conflict`` names the uniqueness clash, when the insert
    can clash, exactly as ``insert_or_conflict`` does.
    """
    if conflict is None:
        record_id = insert_row(store, sql, params)
    else:
        record_id = insert_or_conflict(store, sql, params, conflict=conflict)
    audit_now(store, actor, action, entity, record_id, detail)
    return record_id


def insert_created(
    store: Store,
    sql: str,
    params: tuple[Any, ...],
    *,
    actor: str,
    entity: str,
    detail: str,
    conflict: str | None = None,
) -> int:
    """Insert one row and audit its creation; the ``create`` action.

    Most audited inserts are creations, so the action every caller
    repeated is fixed here; the few non-create audited inserts keep
    ``insert_audited`` with their own action.
    """
    return insert_audited(
        store,
        sql,
        params,
        actor=actor,
        action="create",
        entity=entity,
        detail=detail,
        conflict=conflict,
    )


def fetch_branch_summary(
    store: Store,
    counts: str,
    join: str,
    params: dict[str, Any],
    convert: Callable[[sqlite3.Row], _Result],
) -> list[_Result]:
    """A per-branch summary with zeroes included, in one place.

    The branch head, the left join that keeps quiet branches at
    zero and the grouping/ordering every branch summary repeated;
    ``counts`` and ``join`` are closed literals from the caller,
    with period bounds in the join's ON clause so a branch with no
    matching rows still reads as zero.
    """
    return fetch_results(
        store,
        "SELECT br.id AS branch_id, br.code AS branch_code,"  # noqa: S608
        + counts
        + " FROM branches br"
        + join
        + " GROUP BY br.id ORDER BY br.code",
        params,
        convert=convert,
    )


def fetch_dimension_summary(
    store: Store,
    head: str,
    counts: str,
    join: str,
    group: str,
    params: dict[str, Any],
    convert: Callable[[sqlite3.Row], _Result],
) -> list[_Result]:
    """One zero-row dimension summary, assembled in one place.

    ``head`` names the dimension, ``counts`` the aggregates,
    ``join`` left-joins the counted rows (period bounds in the ON
    clause, so a dimension value with no matching rows reads as
    zero) and ``group`` groups and orders. All four are closed
    literals from the caller; values bind through ``params``. The
    branch summary above is the branch-dimension special case.
    """
    return fetch_results(store, head + counts + join + group, params, convert=convert)


def fetch_bool_dicts(
    store: Store, sql: str, params: tuple[Any, ...] = (), *fields: str
) -> list[dict[str, Any]]:
    """All rows of a query as dicts with 0/1 columns as booleans."""
    return [bool_fields(row, *fields) for row in fetch_dicts(store, sql, params)]


def status_step(move: Callable[..., dict[str, Any]], **fixed: Any) -> Callable[..., dict[str, Any]]:
    """A status verb over one guarded move: actor required, rest fixed.

    The submit/approve/lock shape purchase orders and timesheet
    periods share: the verb implies the target status (and any stamp
    column), the caller supplies only the record id.
    """

    def step(store: Store, *, actor: str, **kwargs: Any) -> dict[str, Any]:
        return move(store, actor=require_actor(actor), **fixed, **kwargs)

    return step


_Result = TypeVar("_Result")


def fetch_result(
    store: Store,
    sql: str,
    params: tuple[Any, ...] = (),
    *,
    missing: str,
    convert: Callable[[sqlite3.Row], _Result],
) -> _Result:
    """One row as a typed result, or a typed not-found; the getter shape.

    ``convert`` is the shape's Row converter from a ``results*`` module:
    the SELECT column list is the contract that shape describes, and
    the converter is the one place the row becomes that shape.
    """
    return convert(fetch_row(store, sql, params, missing=missing))


def fetch_results(
    store: Store,
    sql: str,
    params: tuple[Any, ...] | dict[str, Any] = (),
    *,
    convert: Callable[[sqlite3.Row], _Result],
) -> list[_Result]:
    """All rows of a query as typed results, for the list functions."""
    return [convert(row) for row in store.connection.execute(sql, params).fetchall()]


def fetch_limited(
    store: Store,
    sql: str,
    params: tuple[Any, ...] | dict[str, Any],
    convert: Callable[[sqlite3.Row], _Result],
    limit: int,
) -> list[_Result]:
    """A list query with its limit validated and bound in one place.

    The shape every ``list_*`` shares: the caller writes the SELECT
    and its filters and ordering, and the LIMIT clause - with the
    positive-limit guard no list may forget - is appended here,
    positional or named to match the caller's parameters.
    """
    require_limit(limit)
    if isinstance(params, dict):
        return fetch_results(
            store, sql + " LIMIT :limit", {**params, "limit": limit}, convert=convert
        )
    return fetch_results(store, sql + " LIMIT ?", (*params, limit), convert=convert)


def fetch_filtered(
    store: Store,
    select: str,
    filters: dict[str, tuple[str, Any]],
    *,
    order: str,
    convert: Callable[[sqlite3.Row], _Result],
    limit: int = 200,
    extra_where: tuple[str, ...] = (),
    params: dict[str, Any] | None = None,
) -> list[_Result]:
    """A list query over optional filters, in one place.

    Each filter maps its parameter name to ``(condition, value)`` -
    the condition a closed literal naming ``:name`` - and becomes
    ``(:name IS NULL OR condition)``, so an unset filter matches
    everything and a set one binds its value; no list restates the
    null-or-match shape per column. ``extra_where`` carries the few
    conditions that are not optional filters (a pending flag, a
    period bound) with their values in ``params``. ``select``,
    conditions and ``order`` are closed literals from the caller,
    never input.
    """
    clauses = [f"(:{name} IS NULL OR {condition})" for name, (condition, _value) in filters.items()]
    bound = {name: value for name, (_condition, value) in filters.items()}
    bound.update(params or {})
    where = " AND ".join([*clauses, *extra_where])
    return fetch_limited(
        store,
        select + " WHERE " + where + " ORDER BY " + order,
        bound,
        convert,
        limit,
    )


def row_converter(shape: type[_Result], *bool_field_names: str) -> Callable[[sqlite3.Row], _Result]:
    """The Row converter for one typed result shape, in one place.

    ``shape`` is the ``TypedDict`` the SELECT list mirrors; the cast
    here is the single Row boundary every ``results*`` module shares,
    with any 0/1 columns named for presentation as booleans. Shapes
    whose converter derives extra keys keep their own function.
    """
    del shape  # typing only: the SELECT list is the runtime contract

    def convert(row: sqlite3.Row) -> _Result:
        return cast(_Result, bool_fields(row, *bool_field_names))

    return convert


def with_days_overdue(rows: list[Any], today: date, *, due_field: str, field: str) -> list[Any]:
    """Due rows with ``days_overdue`` derived from their due date.

    The enrichment every overdue list presents - chronic reviews,
    dental work, nutrition reviews, wellness checks, parasite
    cover - so the arithmetic and its clamping at zero live once.
    """
    return [
        {**row, "days_overdue": overdue_days(today, row[due_field], field=field)} for row in rows
    ]


def without_working_column(rows: list[Any], column: str) -> list[Any]:
    """Rows without the working column their SQL computed for ordering.

    Overdue lists compute a ``due_on`` (or similar) in SQL purely for
    the days-overdue arithmetic; it is not part of the shape presented
    to callers, so it is stripped in one place rather than per list.
    """
    return [{key: value for key, value in row.items() if key != column} for row in rows]


def fetch_overdue(
    store: Store,
    sql: str,
    params: dict[str, Any],
    convert: Callable[[sqlite3.Row], _Result],
    *,
    as_of: str | None,
    limit: int,
    due_field: str,
    field: str,
) -> list[Any]:
    """An overdue list in one place: as-of, limit, fetch, days overdue.

    The shape every due/overdue list repeated - parse the as-of date
    with its limit, bind it as ``:today`` for the caller's due-date
    comparison (``<=`` or ``<`` stays the caller's rule), fetch
    limited, and present ``days_overdue`` beside each row.
    """
    today = parse_as_of(as_of, limit=limit)
    rows = fetch_limited(store, sql, {**params, "today": today.isoformat()}, convert, limit)
    return with_days_overdue(rows, today, due_field=due_field, field=field)


def result_getter(
    select: str,
    alias: str,
    label: str,
    convert: Callable[[sqlite3.Row], _Result],
    *,
    id_field: str | None = None,
) -> Callable[[Store, int], _Result]:
    """One typed getter by id, built from its SELECT, alias and label.

    The validate-id, fetch-one, name-the-missing-record shape every
    domain getter repeated. The WHERE clause is always the id of the
    SELECT's table alias (``""`` when it has none) and the id field
    is ``"<label> id"`` unless ``id_field`` names it otherwise, so
    neither is restated at every getter.
    """
    where = f" WHERE {alias}.id = ?" if alias else " WHERE id = ?"
    id_field = id_field or f"{label} id"

    def get(store: Store, record_id: int | None = None, **named: int) -> _Result:
        # CLI dispatch passes the id by its argument name
        # (``admission_id=``); domain callers pass it positionally.
        if record_id is None:
            record_id = next(iter(named.values()))
        require_positive_id(record_id, field=id_field)
        return fetch_result(
            store,
            select + where,
            (record_id,),
            missing=f"{label} {record_id} does not exist",
            convert=convert,
        )

    return get


def dimension_rows(values: tuple[str, ...], column: str) -> str:
    """A zero-row dimension SELECT over a closed value tuple, in one place.

    Each value becomes ``SELECT <index> AS ord, '<value>' AS <column>``
    unioned in tuple order, so a summary cross-joined against it lists
    every value - zeroes included - in declaration order. Values and
    column are closed literals from the caller (a domain tuple), never
    input.
    """
    return " UNION ALL ".join(
        f"SELECT {index} AS ord, '{value}' AS {column}" for index, value in enumerate(values)
    )


def count_columns(alias: str, column: str, pairs: tuple[tuple[str, str], ...]) -> str:
    """Per-value count columns for a summary SELECT, in one place.

    Each ``(value, output alias)`` pair becomes
    ``COALESCE(SUM(alias.column = 'value'), 0) AS output,`` - the
    shape every status/type summary repeated value by value. Alias,
    column and values are closed literals from the caller (a domain
    status tuple), never input.
    """
    return "".join(
        f" COALESCE(SUM({alias}.{column} = '{value}'), 0) AS {output}," for value, output in pairs
    )


def metric_trend(
    store: Store,
    *,
    table: str,
    owner_column: str,
    owner_id: int,
    metrics: tuple[tuple[str, str, int], ...],
    time_column: str = "recorded_at",
) -> dict[str, Any]:
    """First/latest/min/max/average/count per metric over a timeline.

    Aggregated in SQL, never by loading the timeline into Python; the
    shape surgery vitals, ward observation charts and critical-care
    monitoring share. Each metric is ``(column, output name, scale)``
    - a scale above 1 presents the stored integer divided by it as
    exact decimal text (temperature tenths), and the average is
    presented in the same unit rounded to two places. First and
    latest are the earliest and most recent recorded values of that
    metric (a later row's gap never hides them), judged by
    ``time_column`` then id. Table and column names are closed
    literals from the caller, never input.
    """

    def endpoint(column: str, direction: str) -> str:
        return (
            f"(SELECT {column} FROM {table} WHERE {owner_column} = ?"  # noqa: S608
            f" AND {column} IS NOT NULL ORDER BY {time_column} {direction},"
            f" id {direction} LIMIT 1)"
        )

    aggregates = ", ".join(
        f"MIN({column}) AS {column}_min, MAX({column}) AS {column}_max,"
        f" AVG({column}) AS {column}_avg, COUNT({column}) AS {column}_count,"
        f" {endpoint(column, 'ASC')} AS {column}_first,"
        f" {endpoint(column, 'DESC')} AS {column}_latest"
        for column, _name, _scale in metrics
    )
    row = store.connection.execute(
        f"SELECT COUNT(*) AS observations, {aggregates}"  # noqa: S608
        f" FROM {table} WHERE {owner_column} = ?",
        (*[owner_id] * (2 * len(metrics)), owner_id),
    ).fetchone()
    latest = store.connection.execute(
        f"SELECT {time_column} AS stamp FROM {table} WHERE {owner_column} = ?"  # noqa: S608
        f" ORDER BY {time_column} DESC, id DESC LIMIT 1",
        (owner_id,),
    ).fetchone()
    summary: dict[str, Any] = {"observations": int(row["observations"])}
    for column, name, scale in metrics:
        average = row[f"{column}_avg"]
        summary[name] = {
            "first": _scaled(row[f"{column}_first"], scale),
            "latest": _scaled(row[f"{column}_latest"], scale),
            "min": _scaled(row[f"{column}_min"], scale),
            "max": _scaled(row[f"{column}_max"], scale),
            "avg": round(float(average) / scale, 2) if average is not None else None,
            "count": int(row[f"{column}_count"]),
        }
    summary["latest_recorded_at"] = latest["stamp"] if latest is not None else None
    return summary


def _scaled(value: Any, scale: int) -> str | int | None:
    if value is None:
        return None
    return format_decimal(Decimal(int(value)) / scale) if scale != 1 else int(value)
