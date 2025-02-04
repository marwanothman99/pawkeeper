"""Dental charts and per-tooth findings.

A chart is one veterinarian's examination of one animal's mouth on
one day, graded overall 0 (healthy) to 4 (severe). Findings record
the state of individual teeth by modified Triadan code: three
digits, quadrant 1-4 then position 01-11, a species-agnostic
superset (a dog's 411 and a cat's 309 both fit; codes no species
has, like 100 or 412, refuse). One finding per tooth per chart, so
a missing tooth cannot also be recorded fractured in the same
examination.

The overall grade must cover the findings: a finding's severity
(0-3, where healthy and missing teeth carry 0 and every other
finding at least 1) may not exceed the chart's overall grade, so a
grade-1 mouth cannot quietly contain a severity-3 periodontal
tooth. The grade may sit above every finding - it is the
examiner's judgement of the whole mouth, not a maximum.
Treatments planned from a chart live in
``vetora.dental_treatments``.
"""

from __future__ import annotations

import re
from datetime import date

from vetora.clinical import get_visit
from vetora.common import (
    audit_now,
    fetch_result,
    fetch_results,
    insert_or_conflict,
    now_iso,
    require_same_animal,
)
from vetora.errors import ValidationError
from vetora.registry import get_animal, require_active_veterinarian
from vetora.results_dental import (
    DentalChart,
    DentalChartDetail,
    ToothFinding,
    dental_chart_from_row,
    tooth_finding_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_date,
    require_actor,
    require_bounded_int,
    require_choice,
    require_limit,
    require_positive_id,
    utc_today,
)

FINDINGS = (
    "healthy",
    "plaque",
    "tartar",
    "gingivitis",
    "periodontal",
    "fracture",
    "missing",
    "resorption",
    "mobility",
)
# Findings that describe an absent or sound tooth carry no severity;
# every other finding is at least mild (1) by definition.
UNSEVERED_FINDINGS = ("healthy", "missing")
MAX_OVERALL_GRADE = 4
MAX_SEVERITY = 3
_TOOTH_CODE = re.compile(r"^[1-4](0[1-9]|1[01])$")

CHART_SELECT = (
    "SELECT c.id, c.animal_id, a.name AS animal_name, c.visit_id,"
    " c.examined_by, s.full_name AS examined_by_name, c.examined_on,"
    " c.overall_grade, c.notes, c.created_by, c.created_at"
    " FROM dental_charts c JOIN animals a ON a.id = c.animal_id"
    " JOIN staff s ON s.id = c.examined_by"
)
FINDING_SELECT = (
    "SELECT id, chart_id, tooth_code, finding, severity, note,"
    " created_by, created_at FROM tooth_findings"
)


def require_tooth_code(value: str) -> str:
    """A modified Triadan code: quadrant 1-4, position 01-11."""
    cleaned = value.strip()
    if not _TOOTH_CODE.match(cleaned):
        raise ValidationError(
            f"tooth code must be a Triadan code (quadrant 1-4, position"
            f" 01-11, e.g. 104), got {value!r}"
        )
    return cleaned


def require_not_future(day: date, *, field: str) -> date:
    if day > utc_today():
        raise ValidationError(f"{field} must not be in the future")
    return day


def create_dental_chart(
    store: Store,
    *,
    actor: str,
    animal_id: int,
    examined_by: int,
    examined_on: str,
    overall_grade: int,
    visit_id: int | None = None,
    notes: str | None = None,
) -> DentalChart:
    actor = require_actor(actor)
    grade = require_bounded_int(
        overall_grade, field="overall grade", minimum=0, maximum=MAX_OVERALL_GRADE
    )
    examined = require_not_future(parse_date(examined_on, field="examined on"), field="examined on")
    clean_notes = optional_text(notes, field="notes", max_length=2000)
    with store.transaction():
        get_animal(store, animal_id)
        require_active_veterinarian(store, examined_by)
        if visit_id is not None:
            require_same_animal(get_visit(store, visit_id), animal_id, label="visit")
        chart_id = insert_or_conflict(
            store,
            "INSERT INTO dental_charts (animal_id, visit_id, examined_by,"
            " examined_on, overall_grade, notes, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                animal_id,
                visit_id,
                examined_by,
                examined.isoformat(),
                grade,
                clean_notes,
                actor,
                now_iso(),
            ),
            conflict=f"dental chart for animal {animal_id} already exists",
        )
        audit_now(store, actor, "create", "dental_chart", chart_id, f"grade {grade}")
    return get_dental_chart(store, chart_id)


def get_dental_chart(store: Store, chart_id: int) -> DentalChart:
    require_positive_id(chart_id, field="dental chart id")
    missing = f"dental chart {chart_id} does not exist"
    sql = CHART_SELECT + " WHERE c.id = ?"
    return fetch_result(store, sql, (chart_id,), missing=missing, convert=dental_chart_from_row)


def list_dental_charts(
    store: Store,
    *,
    animal_id: int | None = None,
    examined_by: int | None = None,
    limit: int = 200,
) -> list[DentalChart]:
    require_limit(limit)
    return fetch_results(
        store,
        CHART_SELECT + " WHERE (:animal IS NULL OR c.animal_id = :animal)"
        " AND (:examiner IS NULL OR c.examined_by = :examiner)"
        " ORDER BY c.examined_on DESC, c.id DESC LIMIT :limit",
        {"animal": animal_id, "examiner": examined_by, "limit": limit},
        convert=dental_chart_from_row,
    )


def latest_dental_chart(store: Store, animal_id: int) -> DentalChart | None:
    charts = list_dental_charts(store, animal_id=animal_id, limit=1)
    return charts[0] if charts else None


def add_tooth_finding(
    store: Store,
    *,
    actor: str,
    chart_id: int,
    tooth_code: str,
    finding: str,
    severity: int = 0,
    note: str | None = None,
) -> ToothFinding:
    actor = require_actor(actor)
    code = require_tooth_code(tooth_code)
    require_choice(finding, FINDINGS, field="finding")
    level = require_bounded_int(severity, field="severity", minimum=0, maximum=MAX_SEVERITY)
    if finding in UNSEVERED_FINDINGS and level != 0:
        raise ValidationError(f"a {finding} tooth carries severity 0, got {level}")
    if finding not in UNSEVERED_FINDINGS and level == 0:
        raise ValidationError(f"a {finding} finding needs severity 1-{MAX_SEVERITY}")
    clean_note = optional_text(note, field="note", max_length=500)
    with store.transaction():
        chart = get_dental_chart(store, chart_id)
        if level > chart["overall_grade"]:
            raise ValidationError(
                f"severity {level} exceeds chart {chart_id}'s overall grade"
                f" {chart['overall_grade']}; the grade must cover its findings"
            )
        finding_id = insert_or_conflict(
            store,
            "INSERT INTO tooth_findings (chart_id, tooth_code, finding,"
            " severity, note, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (chart_id, code, finding, level, clean_note, actor, now_iso()),
            conflict=f"tooth {code} already has a finding on chart {chart_id}",
        )
        audit_now(store, actor, "create", "tooth_finding", finding_id, f"{code} {finding}")
    missing = f"tooth finding {finding_id} does not exist"
    sql = FINDING_SELECT + " WHERE id = ?"
    return fetch_result(store, sql, (finding_id,), missing=missing, convert=tooth_finding_from_row)


def list_tooth_findings(store: Store, *, chart_id: int) -> list[ToothFinding]:
    get_dental_chart(store, chart_id)
    return fetch_results(
        store,
        FINDING_SELECT + " WHERE chart_id = ? ORDER BY tooth_code",
        (chart_id,),
        convert=tooth_finding_from_row,
    )


def dental_chart_detail(store: Store, chart_id: int) -> DentalChartDetail:
    return {
        "chart": get_dental_chart(store, chart_id),
        "findings": list_tooth_findings(store, chart_id=chart_id),
    }
