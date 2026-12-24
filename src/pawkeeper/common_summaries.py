"""Shared summary and trend aggregation helpers.

Split from ``pawkeeper.common``: per-branch and per-dimension summaries
(zero rows included), the dimension/count SQL fragments they share,
and the metric-trend aggregation over a vitals timeline, and the overdue-list
shape every due list presents.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import Any, TypeVar

from pawkeeper.branches import branch_filter_id
from pawkeeper.common import fetch_limited, fetch_results
from pawkeeper.store import Store
from pawkeeper.validation import (
    format_decimal,
    optional_period_bounds,
    overdue_days,
    parse_as_of,
)

_Result = TypeVar("_Result")


def fetch_branch_summary(
    store: Store,
    counts: str,
    join: str,
    params: dict[str, Any],
    convert: Callable[[sqlite3.Row], _Result],
    *,
    prefix: str = "",
    where: str = "",
) -> list[_Result]:
    """A per-branch summary with zeroes included, in one place.

    The branch head, the left join that keeps quiet branches at
    zero and the grouping/ordering every branch summary repeated;
    ``counts`` and ``join`` are closed literals from the caller,
    with period bounds in the join's ON clause so a branch with no
    matching rows still reads as zero. ``prefix`` carries a CTE
    pre-aggregation (so a summary joining two child tables cannot
    multiply its figures) and ``where`` a branch filter, for the
    summaries that used to hand-roll this head around them.
    """
    return fetch_results(
        store,
        prefix  # noqa: S608 - closed literal fragments from the caller
        + " SELECT br.id AS branch_id, br.code AS branch_code,"
        + counts
        + " FROM branches br"
        + join
        + where
        + " GROUP BY br.id ORDER BY br.code, br.id",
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


def fetch_period_dimension(
    store: Store,
    values: tuple[str, ...],
    column: str,
    counts: str,
    *,
    table: str,
    alias: str,
    time_column: str,
    convert: Callable[[sqlite3.Row], _Result],
    branch: str | int | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
) -> list[_Result]:
    """A zero-row dimension summary scoped by branch and period.

    The shape category, source and harm summaries share: every
    value in declaration order, counted rows left-joined on the
    dimension column with the branch and period bounds in the ON
    clause so quiet values read as zero. Table, alias and column
    names are closed literals from the caller.
    """
    start, end = optional_period_bounds(from_date, to_date)
    return fetch_dimension_summary(
        store,
        f"SELECT d.{column} AS {column},",
        counts,
        f" FROM ({dimension_rows(values, column)}) d"
        f" LEFT JOIN {table} {alias} ON {alias}.{column} = d.{column}"
        f" AND (:branch_id IS NULL OR {alias}.branch_id = :branch_id)"
        f" AND (:start IS NULL OR {alias}.{time_column} >= :start)"
        f" AND (:end IS NULL OR {alias}.{time_column} < :end)",
        f" GROUP BY d.{column} ORDER BY d.ord",
        {"branch_id": branch_filter_id(store, branch), "start": start, "end": end},
        convert,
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
