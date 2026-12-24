"""Core helpers shared by every domain module, kept in exactly one place.

State-machine guards live in ``pawkeeper.common_guards`` and summary /
trend aggregation in ``pawkeeper.common_summaries``; this module keeps
the mutation, insert and fetch shapes every domain uses.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import wraps
from typing import Any, ParamSpec, TypeVar, cast

from pawkeeper.errors import ConflictError, NotFoundError
from pawkeeper.store import Store
from pawkeeper.validation import (
    format_instant,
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


_P = ParamSpec("_P")
_R = TypeVar("_R")


def mutating(function: Callable[_P, _R]) -> Callable[_P, _R]:
    """Run a domain mutation inside :func:`mutation`.

    The decorated function takes ``store`` first and the audited
    ``actor`` as a keyword; the actor it sees is the cleaned one
    audit rows record, and the whole body - final read-back
    included - runs in the one transaction, so a failure anywhere
    rolls the write back rather than committing half of it.
    """

    @wraps(function)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        store = cast(Store, args[0])
        with mutation(store, cast(str, kwargs["actor"])) as actor:
            kwargs["actor"] = actor
            return function(*args, **kwargs)

    return wrapper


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
