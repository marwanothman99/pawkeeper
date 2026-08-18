"""Health plan entitlements: consuming what the plan includes.

One usage row is one included item consumed - a vaccination, a
health check or a parasite treatment - with the list value it
carried, so a cancellation settlement can compare paid-to-date
against value used. Included counts renew each term year (the
anniversary year of the enrolment, see
``vetora.health_plans.entitlement_window``) and usage may not
exceed the count for the year it falls in. A paused enrolment is
frozen: no entitlement may be consumed until it resumes, and a
cancelled or completed enrolment consumes nothing more. The
dental discount is a percent that applies while the enrolment
runs, not a counted item, so it has no usage rows.
"""

from __future__ import annotations

import json
from datetime import date
from typing import TypedDict

from vetora.common import fetch_filtered, insert_created, mutation, now_iso, result_getter
from vetora.errors import InvalidStateError, ValidationError
from vetora.health_plan_enrolments import get_plan_enrolment
from vetora.health_plans import (
    ENTITLEMENT_TYPES,
    INCLUDED_COLUMNS,
    entitlement_window,
    get_health_plan,
    included_count,
)
from vetora.money import parse_cents, require_non_negative
from vetora.results_health_plans import (
    EntitlementBalance,
    EntitlementUsage,
    entitlement_usage_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_as_of,
    parse_date,
    parse_past_or_today,
    require_choice,
    require_positive_id,
)


class _OveruseTally(TypedDict):
    count: int
    window_end: str
    included: int
    branch_id: int
    detail_head: str


USAGE_SELECT = (
    "SELECT u.id, u.enrolment_id, e.animal_id, a.name AS animal_name,"
    " p.code AS plan_code, e.branch_id, b.code AS branch_code,"
    " u.entitlement_type, u.used_on, u.linked_record_reference,"
    " u.value_cents, u.created_by, u.created_at"
    " FROM plan_entitlement_usage u"
    " JOIN plan_enrolments e ON e.id = u.enrolment_id"
    " JOIN animals a ON a.id = e.animal_id"
    " JOIN health_plans p ON p.id = e.plan_id"
    " JOIN branches b ON b.id = e.branch_id"
)


def record_entitlement_usage(
    store: Store,
    *,
    actor: str,
    enrolment_id: int,
    entitlement_type: str,
    used_on: str | None = None,
    linked_record_reference: str | None = None,
    value: str = "0",
) -> EntitlementUsage:
    with mutation(store, actor) as actor:
        require_choice(entitlement_type, ENTITLEMENT_TYPES, field="entitlement type")
        used = parse_past_or_today(used_on, field="used on")
        reference = optional_text(
            linked_record_reference, field="linked record reference", max_length=200
        )
        value_cents = require_non_negative(parse_cents(value, field="value"), field="value")
        if value_cents > 10_000_000:
            raise ValidationError("value must be at most 100000.00")
        enrolment = get_plan_enrolment(store, enrolment_id)
        if enrolment["stored_status"] == "paused":
            raise InvalidStateError(
                f"plan enrolment {enrolment_id} is paused; entitlement use is frozen"
                " until it resumes"
            )
        if enrolment["stored_status"] != "active":
            raise InvalidStateError(
                f"plan enrolment {enrolment_id} is {enrolment['stored_status']}"
                " and cannot consume entitlements"
            )
        started = parse_date(enrolment["started_on"], field="started on")
        ends = parse_date(enrolment["ends_on"], field="ends on")
        if used < started or used > ends:
            raise ValidationError(
                f"used on must fall inside the enrolment term"
                f" {enrolment['started_on']}..{enrolment['ends_on']}"
            )
        plan = get_health_plan(store, enrolment["plan_id"])
        included = included_count(plan, entitlement_type)
        if included == 0:
            raise InvalidStateError(
                f"health plan {plan['code']} includes no {entitlement_type} entitlement"
            )
        window_start, window_end = entitlement_window(started, ends, used)
        used_count = _used_in_window(
            store, enrolment_id, entitlement_type, window_start, window_end
        )
        if used_count >= included:
            raise InvalidStateError(
                f"plan enrolment {enrolment_id} has used all {included}"
                f" {entitlement_type} entitlement(s) for the term year"
                f" {window_start.isoformat()}..{window_end.isoformat()}"
            )
        usage_id = insert_created(
            store,
            "INSERT INTO plan_entitlement_usage (enrolment_id, entitlement_type,"
            " used_on, linked_record_reference, value_cents, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                enrolment_id,
                entitlement_type,
                used.isoformat(),
                reference,
                value_cents,
                actor,
                now_iso(),
            ),
            actor=actor,
            entity="plan_entitlement_usage",
            detail=f"{entitlement_type} enrolment {enrolment_id}",
        )
    return get_entitlement_usage(store, usage_id)


def _used_in_window(
    store: Store, enrolment_id: int, entitlement_type: str, start: date, end: date
) -> int:
    row = store.connection.execute(
        "SELECT COUNT(*) FROM plan_entitlement_usage WHERE enrolment_id = ?"
        " AND entitlement_type = ? AND used_on >= ? AND used_on <= ?",
        (enrolment_id, entitlement_type, start.isoformat(), end.isoformat()),
    ).fetchone()
    return int(row[0])


get_entitlement_usage = result_getter(
    USAGE_SELECT, "u", "entitlement usage", entitlement_usage_from_row, id_field="usage id"
)


def list_entitlement_usage(
    store: Store,
    *,
    enrolment_id: int | None = None,
    entitlement_type: str | None = None,
    limit: int = 200,
) -> list[EntitlementUsage]:
    if enrolment_id is not None:
        require_positive_id(enrolment_id, field="enrolment id")
    require_choice(entitlement_type, ENTITLEMENT_TYPES, field="entitlement type")
    return fetch_filtered(
        store,
        USAGE_SELECT,
        {
            "enrolment_id": ("u.enrolment_id = :enrolment_id", enrolment_id),
            "entitlement_type": ("u.entitlement_type = :entitlement_type", entitlement_type),
        },
        order="u.used_on DESC, u.id DESC",
        convert=entitlement_usage_from_row,
        limit=limit,
    )


def entitlement_balance(
    store: Store, *, enrolment_id: int, as_of: str | None = None
) -> list[EntitlementBalance]:
    """Included, used and remaining per type for the current term year."""
    enrolment = get_plan_enrolment(store, enrolment_id)
    plan = get_health_plan(store, enrolment["plan_id"])
    started = parse_date(enrolment["started_on"], field="started on")
    ends = parse_date(enrolment["ends_on"], field="ends on")
    judged = min(max(parse_as_of(as_of), started), ends)
    window_start, window_end = entitlement_window(started, ends, judged)
    counts = store.connection.execute(
        "SELECT entitlement_type, COUNT(*) AS used FROM plan_entitlement_usage"
        " WHERE enrolment_id = ? AND used_on >= ? AND used_on <= ?"
        " GROUP BY entitlement_type",
        (enrolment_id, window_start.isoformat(), window_end.isoformat()),
    ).fetchall()
    used_by_type = {str(row["entitlement_type"]): int(row["used"]) for row in counts}
    balances: list[EntitlementBalance] = []
    for entitlement_type in ENTITLEMENT_TYPES:
        included = included_count(plan, entitlement_type)
        used = used_by_type.get(entitlement_type, 0)
        balances.append(
            {
                "enrolment_id": enrolment_id,
                "entitlement_type": entitlement_type,
                "included": included,
                "used": used,
                "remaining": max(included - used, 0),
                "window_start_on": window_start.isoformat(),
                "window_end_on": window_end.isoformat(),
            }
        )
    return balances


def entitlement_overuse(
    store: Store, *, branch_id: int | None = None
) -> list[tuple[int, str, int]]:
    """Enrolments whose usage exceeds an included count in a term year.

    The domain refuses this at record time, so a finding means the
    rows were written around it. SQL first narrows to enrolment /
    type pairs whose total usage could exceed the allowance at
    all; only those enrolments' usage is loaded (bound through
    ``json_each``) to judge each term-year window exactly.
    Returns ``(enrolment_id, detail, branch_id)`` rows.
    """
    suspects = store.connection.execute(
        "SELECT u.enrolment_id FROM plan_entitlement_usage u"
        " JOIN plan_enrolments e ON e.id = u.enrolment_id"
        " JOIN health_plans p ON p.id = e.plan_id"
        " WHERE (:branch_id IS NULL OR e.branch_id = :branch_id)"
        " GROUP BY u.enrolment_id, u.entitlement_type"
        " HAVING COUNT(*) > CASE u.entitlement_type"
        "   WHEN 'vaccination' THEN p.vaccinations_included"
        "   WHEN 'health_check' THEN p.health_checks_included"
        "   ELSE p.parasite_treatments_included END",
        {"branch_id": branch_id},
    ).fetchall()
    enrolment_ids = sorted({int(row[0]) for row in suspects})
    if not enrolment_ids:
        return []
    rows = store.connection.execute(
        "SELECT u.enrolment_id, u.entitlement_type, u.used_on,"
        " e.started_on, e.ends_on, e.branch_id, a.name AS animal_name,"
        " p.code AS plan_code, p.vaccinations_included,"
        " p.health_checks_included, p.parasite_treatments_included"
        " FROM plan_entitlement_usage u"
        " JOIN plan_enrolments e ON e.id = u.enrolment_id"
        " JOIN animals a ON a.id = e.animal_id"
        " JOIN health_plans p ON p.id = e.plan_id"
        " WHERE u.enrolment_id IN (SELECT value FROM json_each(?))"
        " ORDER BY u.enrolment_id, u.entitlement_type, u.used_on, u.id",
        (json.dumps(enrolment_ids),),
    ).fetchall()
    tallies: dict[tuple[int, str, str], _OveruseTally] = {}
    for row in rows:
        started = parse_date(str(row["started_on"]), field="started on")
        ends = parse_date(str(row["ends_on"]), field="ends on")
        used_on = parse_date(str(row["used_on"]), field="used on")
        window_start, window_end = entitlement_window(started, ends, used_on)
        key = (int(row["enrolment_id"]), str(row["entitlement_type"]), window_start.isoformat())
        tally = tallies.setdefault(
            key,
            {
                "count": 0,
                "window_end": window_end.isoformat(),
                "included": int(row[INCLUDED_COLUMNS[str(row["entitlement_type"])]]),
                "branch_id": int(row["branch_id"]),
                "detail_head": f"{row['animal_name']} on {row['plan_code']}"
                f" used {row['entitlement_type']}",
            },
        )
        tally["count"] += 1
    findings = []
    for (enrolment_id, _type, window_start_on), tally in sorted(tallies.items()):
        if tally["count"] > tally["included"]:
            findings.append(
                (
                    enrolment_id,
                    f"{tally['detail_head']} {tally['count']} times in the term year"
                    f" {window_start_on}..{tally['window_end']}"
                    f" but only {tally['included']} included",
                    tally["branch_id"],
                )
            )
    return findings
