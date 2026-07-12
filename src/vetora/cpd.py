"""Continuing professional development records and targets.

A record is one completed activity with exact hours in tenths;
a requirement is the target hours for a staff role in a calendar
year. Summaries judge every active staff member against their
role's target for the year - staff with no CPD at all appear with
zero hours, because a shortfall list that only names people who
recorded something would miss exactly the people it exists for.
No requirement row for a role/year means no target was set: the
summary says so (``target_hours: null``) rather than assuming one,
and shortfall lists only name staff a target actually binds.
"""

from __future__ import annotations

from vetora.branches import branch_filter_id
from vetora.common import (
    audit_now,
    fetch_filtered,
    fetch_results,
    insert_created,
    mutation,
    now_iso,
    result_getter,
)
from vetora.common_summaries import dimension_rows, fetch_dimension_summary
from vetora.errors import ValidationError
from vetora.registry import STAFF_ROLES, require_active_staff
from vetora.results_cpd import (
    CpdCategorySummary,
    CpdRecord,
    CpdRequirement,
    CpdStaffSummary,
    cpd_category_summary_from_row,
    cpd_record_from_row,
    cpd_requirement_from_row,
    cpd_staff_summary_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_decimal,
    parse_past_date,
    require_bounded_int,
    require_choice,
    require_positive_id,
    require_text,
    utc_today,
)

CPD_CATEGORIES = ("clinical", "management", "welfare", "other")
MAX_ACTIVITY_HOURS_TENTHS = 1000
MAX_TARGET_HOURS_TENTHS = 10000

_RECORD_SELECT = (
    "SELECT c.id, c.staff_id, s.full_name AS staff_name, s.role AS staff_role,"
    " s.branch_id, b.code AS branch_code, c.title, c.provider, c.completed_on,"
    " c.hours_tenths, c.category, c.evidence_reference, c.created_by, c.created_at"
    " FROM cpd_records c JOIN staff s ON s.id = c.staff_id"
    " JOIN branches b ON b.id = s.branch_id"
)
_REQUIREMENT_SELECT = (
    "SELECT id, role, year, target_hours_tenths, created_by, created_at,"
    " updated_by, updated_at FROM cpd_requirements"
)


def parse_hours_tenths(value: str, *, field: str, maximum_tenths: int) -> int:
    """Exact decimal hours as tenths; a second decimal place refuses."""
    tenths = int(parse_decimal(value, field=field, max_places=1) * 10)
    if tenths > maximum_tenths:
        raise ValidationError(f"{field} must be at most {maximum_tenths // 10} hours")
    return tenths


def _clean_year(year: int | None) -> int:
    cleaned = utc_today().year if year is None else year
    return require_bounded_int(cleaned, field="year", minimum=2000, maximum=2100)


def record_cpd(
    store: Store,
    *,
    actor: str,
    staff_id: int,
    title: str,
    provider: str,
    completed_on: str,
    hours: str,
    category: str,
    evidence_reference: str | None = None,
) -> CpdRecord:
    with mutation(store, actor) as actor:
        require_positive_id(staff_id, field="staff id")
        clean_title = require_text(title, field="activity title", max_length=200)
        clean_provider = require_text(provider, field="provider", max_length=120)
        completed = parse_past_date(completed_on, field="completed on")
        tenths = parse_hours_tenths(hours, field="hours", maximum_tenths=MAX_ACTIVITY_HOURS_TENTHS)
        require_choice(category, CPD_CATEGORIES, field="category")
        evidence = optional_text(evidence_reference, field="evidence reference", max_length=200)
        require_active_staff(store, staff_id)
        record_id = insert_created(
            store,
            "INSERT INTO cpd_records (staff_id, title, provider, completed_on,"
            " hours_tenths, category, evidence_reference, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                staff_id,
                clean_title,
                clean_provider,
                completed.isoformat(),
                tenths,
                category,
                evidence,
                actor,
                now_iso(),
            ),
            actor=actor,
            entity="cpd_record",
            detail=f"{category} {tenths} tenths",
        )
    return get_cpd_record(store, record_id)


get_cpd_record = result_getter(
    _RECORD_SELECT, "c", "cpd record", cpd_record_from_row, id_field="cpd record id"
)


def list_cpd_records(
    store: Store,
    *,
    staff_id: int | None = None,
    category: str | None = None,
    year: int | None = None,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[CpdRecord]:
    if staff_id is not None:
        require_positive_id(staff_id, field="staff id")
    require_choice(category, CPD_CATEGORIES, field="category")
    clean_year = _clean_year(year) if year is not None else None
    return fetch_filtered(
        store,
        _RECORD_SELECT,
        {
            "staff_id": ("c.staff_id = :staff_id", staff_id),
            "category": ("c.category = :category", category),
            "year": ("CAST(strftime('%Y', c.completed_on) AS INTEGER) = :year", clean_year),
            "branch_id": ("s.branch_id = :branch_id", branch_filter_id(store, branch)),
        },
        order="c.completed_on DESC, s.full_name, c.id DESC",
        convert=cpd_record_from_row,
        limit=limit,
    )


def set_cpd_requirement(
    store: Store, *, actor: str, role: str, year: int, target_hours: str
) -> CpdRequirement:
    """State or correct the target for one role and year, audited."""
    with mutation(store, actor) as actor:
        require_choice(role, STAFF_ROLES, field="role")
        clean_year = _clean_year(year)
        tenths = parse_hours_tenths(
            target_hours, field="target hours", maximum_tenths=MAX_TARGET_HOURS_TENTHS
        )
        existing = store.connection.execute(
            "SELECT id FROM cpd_requirements WHERE role = ? AND year = ?",
            (role, clean_year),
        ).fetchone()
        stamp = now_iso()
        if existing is None:
            cursor = store.connection.execute(
                "INSERT INTO cpd_requirements (role, year, target_hours_tenths,"
                " created_by, created_at, updated_by, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (role, clean_year, tenths, actor, stamp, actor, stamp),
            )
            requirement_id = int(cursor.lastrowid or 0)
            action = "create"
        else:
            requirement_id = int(existing[0])
            store.connection.execute(
                "UPDATE cpd_requirements SET target_hours_tenths = ?,"
                " updated_by = ?, updated_at = ? WHERE id = ?",
                (tenths, actor, stamp, requirement_id),
            )
            action = "update"
        audit_now(
            store,
            actor,
            action,
            "cpd_requirement",
            requirement_id,
            f"{role} {clean_year} {tenths} tenths",
        )
    return get_cpd_requirement(store, requirement_id)


get_cpd_requirement = result_getter(
    _REQUIREMENT_SELECT, "", "cpd requirement", cpd_requirement_from_row, id_field="requirement id"
)


def list_cpd_requirements(
    store: Store, *, year: int | None = None, role: str | None = None, limit: int = 200
) -> list[CpdRequirement]:
    require_choice(role, STAFF_ROLES, field="role")
    clean_year = _clean_year(year) if year is not None else None
    return fetch_filtered(
        store,
        _REQUIREMENT_SELECT,
        {
            "year": ("year = :year", clean_year),
            "role": ("role = :role", role),
        },
        order="year DESC, role, id",
        convert=cpd_requirement_from_row,
        limit=limit,
    )


_SUMMARY_SELECT = (
    "SELECT s.id AS staff_id, s.full_name AS staff_name, s.role, s.branch_id,"
    " b.code AS branch_code, :year AS year, COUNT(c.id) AS records,"
    " COALESCE(SUM(c.hours_tenths), 0) AS hours_tenths,"
    " COALESCE(SUM(CASE WHEN c.category = 'clinical'"
    " THEN c.hours_tenths END), 0) AS clinical_tenths,"
    " COALESCE(SUM(CASE WHEN c.category = 'management'"
    " THEN c.hours_tenths END), 0) AS management_tenths,"
    " COALESCE(SUM(CASE WHEN c.category = 'welfare'"
    " THEN c.hours_tenths END), 0) AS welfare_tenths,"
    " COALESCE(SUM(CASE WHEN c.category = 'other'"
    " THEN c.hours_tenths END), 0) AS other_tenths,"
    " q.target_hours_tenths AS target_hours_tenths,"
    " CASE WHEN q.target_hours_tenths IS NULL THEN NULL"
    " ELSE MAX(q.target_hours_tenths - COALESCE(SUM(c.hours_tenths), 0), 0)"
    " END AS shortfall_tenths"
    " FROM staff s JOIN branches b ON b.id = s.branch_id"
    " LEFT JOIN cpd_requirements q ON q.role = s.role AND q.year = :year"
    " LEFT JOIN cpd_records c ON c.staff_id = s.id"
    " AND CAST(strftime('%Y', c.completed_on) AS INTEGER) = :year"
    " WHERE s.active = 1 AND (:branch_id IS NULL OR s.branch_id = :branch_id)"
    " GROUP BY s.id"
)


def _staff_summaries(
    store: Store, *, year: int | None, branch: str | int | None, suffix: str
) -> list[CpdStaffSummary]:
    return fetch_results(
        store,
        _SUMMARY_SELECT + suffix,
        {"year": _clean_year(year), "branch_id": branch_filter_id(store, branch)},
        convert=cpd_staff_summary_from_row,
    )


def cpd_summary(
    store: Store, *, year: int | None = None, branch: str | int | None = None
) -> list[CpdStaffSummary]:
    """Every active staff member's year against their role target."""
    return _staff_summaries(
        store, year=year, branch=branch, suffix=" ORDER BY b.code, s.full_name, s.id"
    )


def cpd_shortfall(
    store: Store, *, year: int | None = None, branch: str | int | None = None
) -> list[CpdStaffSummary]:
    """Active staff below their role target for the year, worst first."""
    return _staff_summaries(
        store,
        year=year,
        branch=branch,
        suffix=" HAVING shortfall_tenths > 0 ORDER BY shortfall_tenths DESC, s.full_name, s.id",
    )


def cpd_category_summary(
    store: Store, *, year: int | None = None, branch: str | int | None = None
) -> list[CpdCategorySummary]:
    """Records, people and hours per category, zeroes included."""
    clean_year = _clean_year(year)
    return fetch_dimension_summary(
        store,
        "SELECT d.category, :year AS year",
        ", COUNT(c.id) AS records, COUNT(DISTINCT c.staff_id) AS staff,"
        " COALESCE(SUM(c.hours_tenths), 0) AS hours_tenths",
        # Closed category tuple; values bind as parameters.
        f" FROM ({dimension_rows(CPD_CATEGORIES, 'category')}) d"  # noqa: S608
        " LEFT JOIN cpd_records c ON c.category = d.category"
        " AND CAST(strftime('%Y', c.completed_on) AS INTEGER) = :year"
        " AND (:branch_id IS NULL OR c.staff_id IN"
        " (SELECT id FROM staff WHERE branch_id = :branch_id))",
        " GROUP BY d.category ORDER BY d.ord",
        {"year": clean_year, "branch_id": branch_filter_id(store, branch)},
        cpd_category_summary_from_row,
    )
