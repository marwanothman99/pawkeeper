"""Travel-certificate reports: validity list and zero-row summaries.

Expiry is derived at the report's as-of date, never stored: an
issued certificate whose travel date is behind the as-of date
counts as expired, one on or after it as upcoming, and the
expiring list is the upcoming issued certificates inside a
chosen number of days - the ones whose journey is close enough
that a missing stamp would still matter. Summaries keep zero
rows per branch and per destination (every country with a rule
or a certificate), so a quiet branch or a rule nobody has used
yet reads as zero rather than vanishing.
"""

from __future__ import annotations

from datetime import timedelta

from pawkeeper.branches import branch_filter_id
from pawkeeper.common import fetch_limited, fetch_results
from pawkeeper.common_summaries import count_columns, fetch_branch_summary
from pawkeeper.results_travel import (
    BranchTravelSummary,
    DestinationTravelSummary,
    TravelCertificate,
    VetTravelSummary,
    branch_summary_from_row,
    destination_summary_from_row,
    travel_certificate_from_row,
    vet_summary_from_row,
)
from pawkeeper.store import Store
from pawkeeper.travel import CERTIFICATE_SELECT
from pawkeeper.validation import parse_as_of, require_bounded_int

_COUNTS = (
    " COUNT(c.id) AS certificates,"
    + count_columns(
        "c",
        "status",
        (("draft", "draft"), ("issued", "issued"), ("used", "used"), ("cancelled", "cancelled")),
    )
    + " COALESCE(SUM(c.status = 'issued' AND c.travel_on < :as_of), 0) AS expired,"
    " COALESCE(SUM(c.status = 'issued' AND c.travel_on >= :as_of), 0)"
    " AS upcoming_issued,"
    " MIN(CASE WHEN c.status = 'issued' AND c.travel_on >= :as_of"
    " THEN c.travel_on END) AS next_travel_on"
)


def _travelling_within(
    store: Store,
    *,
    status: str,
    as_of: str | None,
    within_days: int,
    branch: str | int | None,
    limit: int,
) -> list[TravelCertificate]:
    """Certificates of one status travelling inside the chosen window."""
    require_bounded_int(within_days, field="within days", minimum=0, maximum=366)
    judged = parse_as_of(as_of, limit=limit)
    return fetch_limited(
        store,
        CERTIFICATE_SELECT + " WHERE c.status = :status AND c.travel_on >= :as_of"
        " AND c.travel_on <= :until"
        " AND (:branch_id IS NULL OR c.branch_id = :branch_id)"
        " ORDER BY c.travel_on, c.id",
        {
            "status": status,
            "as_of": judged.isoformat(),
            "until": (judged + timedelta(days=within_days)).isoformat(),
            "branch_id": branch_filter_id(store, branch),
        },
        travel_certificate_from_row,
        limit,
    )


def expiring_certificates(
    store: Store,
    *,
    as_of: str | None = None,
    within_days: int = 30,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[TravelCertificate]:
    """Issued certificates travelling within the next chosen days."""
    return _travelling_within(
        store,
        status="issued",
        as_of=as_of,
        within_days=within_days,
        branch=branch,
        limit=limit,
    )


def drafts_travelling_soon(
    store: Store,
    *,
    branch: str | int | None = None,
    as_of: str | None = None,
    within_days: int = 7,
    limit: int = 200,
) -> list[TravelCertificate]:
    """Drafts travelling soon, while their stamps can still land.

    The worklist behind the quality warning of the same shape:
    a draft inside the window needs its examination, tapeworm
    treatment and issuing veterinarian arranged now, not at the
    ferry terminal.
    """
    return _travelling_within(
        store,
        status="draft",
        as_of=as_of,
        within_days=within_days,
        branch=branch,
        limit=limit,
    )


def branch_travel_summary(store: Store, *, as_of: str | None = None) -> list[BranchTravelSummary]:
    """Certificate counts per branch, zeroes included."""
    judged = parse_as_of(as_of)
    return fetch_branch_summary(
        store,
        _COUNTS,
        " LEFT JOIN travel_certificates c ON c.branch_id = br.id",
        {"as_of": judged.isoformat()},
        branch_summary_from_row,
    )


def destination_travel_summary(
    store: Store, *, as_of: str | None = None, branch: str | int | None = None
) -> list[DestinationTravelSummary]:
    """Certificate counts per destination, rule-only countries at zero."""
    judged = parse_as_of(as_of)
    return fetch_results(
        store,
        "SELECT d.country AS destination_country,"  # noqa: S608 - closed literals
        " EXISTS (SELECT 1 FROM certificate_requirements r"
        " WHERE r.country = d.country) AS has_rule,"
        + _COUNTS
        + " FROM (SELECT country FROM certificate_requirements"
        " UNION SELECT destination_country AS country"
        " FROM travel_certificates) d"
        " LEFT JOIN travel_certificates c"
        " ON c.destination_country = d.country"
        " AND (:branch_id IS NULL OR c.branch_id = :branch_id)"
        " GROUP BY d.country ORDER BY d.country",
        {"as_of": judged.isoformat(), "branch_id": branch_filter_id(store, branch)},
        convert=destination_summary_from_row,
    )


def vet_travel_summary(store: Store, *, as_of: str | None = None) -> list[VetTravelSummary]:
    """Issued-certificate counts per veterinarian, zeroes included.

    Drafts belong to no issuer yet, so a veterinarian's row counts
    only certificates they issued - used, cancelled after issue,
    expired unused and still upcoming, judged at the as-of date.
    """
    judged = parse_as_of(as_of)
    return fetch_results(
        store,
        "SELECT s.id AS staff_id, s.full_name AS staff_name,"  # noqa: S608 - closed literals
        + _COUNTS
        + " FROM staff s"
        " LEFT JOIN travel_certificates c ON c.issuing_vet_id = s.id"
        " WHERE s.role = 'veterinarian'"
        " GROUP BY s.id ORDER BY s.full_name, s.id",
        {"as_of": judged.isoformat()},
        convert=vet_summary_from_row,
    )
