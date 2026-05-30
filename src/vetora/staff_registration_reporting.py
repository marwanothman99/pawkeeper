"""Registration renewal reporting: overdue, expiring, per branch.

The lists a practice manager works from before a renewal lapses:
who is already past their renewal date, who renews inside the
window, and the standing counts per branch with zeroes included.
"""

from __future__ import annotations

from vetora.branches import branch_filter_id
from vetora.common import fetch_results
from vetora.common_summaries import fetch_branch_summary, fetch_overdue
from vetora.results_cpd import (
    ExpiringRegistration,
    OverdueRegistration,
    RegistrationBranchSummary,
    expiring_registration_from_row,
    overdue_registration_from_row,
    registration_branch_summary_from_row,
)
from vetora.staff_registration import REGISTRATION_SELECT
from vetora.store import Store
from vetora.validation import parse_as_of, require_bounded_int


def registration_renewal_overdue(
    store: Store,
    *,
    as_of: str | None = None,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[OverdueRegistration]:
    """Active/lapsed registrations of active staff past renewal."""
    return fetch_overdue(
        store,
        REGISTRATION_SELECT + " WHERE r.status IN ('active', 'lapsed') AND s.active = 1"
        " AND r.renews_on < :today"
        " AND (:branch_id IS NULL OR s.branch_id = :branch_id)"
        " ORDER BY r.renews_on, s.full_name, r.id",
        {"branch_id": branch_filter_id(store, branch)},
        overdue_registration_from_row,
        as_of=as_of,
        limit=limit,
        due_field="renews_on",
        field="renews on",
    )


def registration_expiring(
    store: Store,
    *,
    within_days: int = 90,
    as_of: str | None = None,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[ExpiringRegistration]:
    """Active registrations renewing within the window, soonest first."""
    require_bounded_int(within_days, field="within days", minimum=0, maximum=3650)
    today = parse_as_of(as_of, limit=limit)
    return fetch_results(
        store,
        "SELECT r.id, r.staff_id, s.full_name AS staff_name, s.role AS staff_role,"
        " s.branch_id, b.code AS branch_code, r.body, r.registration_number,"
        " r.registered_on, r.renews_on, r.status, r.status_reason,"
        " r.created_by, r.created_at,"
        " CAST(julianday(r.renews_on) - julianday(:today) AS INTEGER)"
        " AS days_until_renewal"
        " FROM staff_registrations r JOIN staff s ON s.id = r.staff_id"
        " JOIN branches b ON b.id = s.branch_id"
        " WHERE r.status = 'active' AND s.active = 1"
        " AND r.renews_on >= :today"
        " AND r.renews_on <= date(:today, '+' || :within_days || ' days')"
        " AND (:branch_id IS NULL OR s.branch_id = :branch_id)"
        " ORDER BY r.renews_on, s.full_name, r.id LIMIT :limit",
        {
            "today": today.isoformat(),
            "within_days": within_days,
            "branch_id": branch_filter_id(store, branch),
            "limit": limit,
        },
        convert=expiring_registration_from_row,
    )


def registration_branch_summary(
    store: Store, *, as_of: str | None = None
) -> list[RegistrationBranchSummary]:
    """Registration standing per branch, zeroes included."""
    today = parse_as_of(as_of)
    return fetch_branch_summary(
        store,
        " COALESCE(SUM(r.status = 'active'), 0) AS active,"
        " COALESCE(SUM(r.status = 'lapsed'), 0) AS lapsed,"
        " COALESCE(SUM(r.status = 'suspended'), 0) AS suspended,"
        " COALESCE(SUM(r.status IN ('active', 'lapsed')"
        " AND r.renews_on < :today), 0) AS renewal_overdue",
        " LEFT JOIN staff s ON s.branch_id = br.id AND s.active = 1"
        " LEFT JOIN staff_registrations r ON r.staff_id = s.id",
        {"today": today.isoformat()},
        registration_branch_summary_from_row,
    )
