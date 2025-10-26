"""End-of-life reporting: deaths, future bookings, overdue waits, summaries.

``death_summary`` counts deaths per branch and manner (zero rows
included) over an optional period judged by the death.
``future_bookings`` lists the open bookings still ahead for deceased
animals across appointments, boarding, service bookings, tele
consults, home visits and surgery - listed for the operator to
cancel explicitly, because recording a death never cancels anything
by itself.

The overdue lists judge the two waits a client feels: a body still
``arranged`` past the collection window (three days by default,
whatever the arrangement), and individual ashes cremated but still
unreturned past the return window (fourteen days). A wait that
started on day D is overdue once D + days has passed.

The branch summary counts deaths by arrangement type with open
arrangements, ashes awaiting return, condolences sent and deaths
still without one, optionally over a period judged by the death;
branches with no deaths in scope still list with zeroes. The
provider summary groups arrangements by provider name - the unnamed
group included, for burials and client collections with no provider
- by status and cremation type with fee totals, optionally over a
period judged by when the arrangement was made. Fees sum quoted
arrangement fees; the figure is work arranged, not revenue collected.
"""

from __future__ import annotations

from typing import cast

from vetora.body_care import BODY_CARE_SELECT
from vetora.common import fetch_limited, fetch_overdue, fetch_results
from vetora.death import MANNERS
from vetora.registry import get_animal
from vetora.results_end_of_life import (
    BranchEndOfLifeSummary,
    DeathSummaryRow,
    FutureBooking,
    OverdueBodyCare,
    ProviderSummary,
    body_care_from_row,
    branch_summary_from_row,
    death_summary_from_row,
    future_booking_from_row,
    provider_summary_from_row,
)
from vetora.store import Store
from vetora.validation import instant_or_now, optional_period_bounds, require_bounded_int

MAX_OVERDUE_DAYS = 365

# The cremation-type counts both summaries present, over alias ``c``.
_CREMATION_COUNTS = (
    " COALESCE(SUM(c.arrangement_type = 'individual_cremation'), 0)"
    " AS individual_cremations,"
    " COALESCE(SUM(c.arrangement_type = 'communal_cremation'), 0)"
    " AS communal_cremations,"
)


def _overdue(
    store: Store,
    *,
    status: str,
    stamp_column: str,
    arrangement_type: str | None = None,
    as_of: str | None,
    days: int,
    limit: int,
) -> list[OverdueBodyCare]:
    require_bounded_int(days, field="days", minimum=0, maximum=MAX_OVERDUE_DAYS)
    rows = fetch_overdue(
        store,
        # Stamp column is a closed literal from the two callers.
        f"SELECT c.*, date(substr(c.{stamp_column}, 1, 10),"  # noqa: S608
        " '+' || :days || ' days') AS due_on FROM (" + BODY_CARE_SELECT + ") c"
        " WHERE c.status = :status AND due_on < :today"
        " AND (:kind IS NULL OR c.arrangement_type = :kind)"
        f" ORDER BY c.{stamp_column}, c.id",
        {"status": status, "days": days, "kind": arrangement_type},
        body_care_from_row,
        as_of=as_of,
        limit=limit,
        due_field="due_on",
        field="due on",
    )
    # ``due_on`` was the overdue arithmetic's working column, not
    # part of the arrangement shape presented to callers.
    return [
        cast(OverdueBodyCare, {key: value for key, value in row.items() if key != "due_on"})
        for row in rows
    ]


def collection_overdue(
    store: Store, *, as_of: str | None = None, days: int = 3, limit: int = 200
) -> list[OverdueBodyCare]:
    """Bodies still awaiting collection past the window, oldest first."""
    return _overdue(
        store, status="arranged", stamp_column="arranged_at", as_of=as_of, days=days, limit=limit
    )


def ashes_overdue(
    store: Store, *, as_of: str | None = None, days: int = 14, limit: int = 200
) -> list[OverdueBodyCare]:
    """Individual ashes cremated but unreturned past the window."""
    return _overdue(
        store,
        status="cremated",
        stamp_column="cremated_at",
        arrangement_type="individual_cremation",
        as_of=as_of,
        days=days,
        limit=limit,
    )


def branch_summary(
    store: Store, *, from_date: str | None = None, to_date: str | None = None
) -> list[BranchEndOfLifeSummary]:
    """Deaths and aftercare per branch, main branch first."""
    start, end = optional_period_bounds(from_date, to_date)
    return fetch_results(
        store,
        "SELECT b.id AS branch_id, b.code AS branch_code,"  # noqa: S608 - closed literals
        " b.name AS branch_name, COUNT(e.id) AS deaths,"
        + _CREMATION_COUNTS
        + " COALESCE(SUM(c.arrangement_type = 'burial'), 0) AS burials,"
        " COALESCE(SUM(c.arrangement_type = 'client_collection'), 0)"
        " AS client_collections,"
        " COALESCE(SUM(c.arrangement_type = 'donation'), 0) AS donations,"
        " COALESCE(SUM(c.status IN ('arranged', 'collected_by_provider',"
        " 'cremated')), 0) AS arrangements_open,"
        " COALESCE(SUM(c.arrangement_type = 'individual_cremation'"
        " AND c.status = 'cremated'), 0) AS ashes_awaiting_return,"
        " (SELECT COUNT(*) FROM condolence_communications x"
        " JOIN death_records d ON d.id = x.death_record_id"
        " WHERE d.branch_id = b.id"
        " AND (:start IS NULL OR (d.died_at >= :start"
        " AND d.died_at < :end))) AS condolences_sent,"
        " COALESCE(SUM(e.id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM"
        " condolence_communications x WHERE x.death_record_id = e.id)), 0)"
        " AS deaths_without_condolence,"
        " COALESCE(SUM(c.fee_cents), 0) AS body_care_fees_cents"
        " FROM branches b"
        " LEFT JOIN death_records e ON e.branch_id = b.id"
        " AND (:start IS NULL OR (e.died_at >= :start"
        " AND e.died_at < :end))"
        " LEFT JOIN body_care_arrangements c ON c.death_record_id = e.id"
        " GROUP BY b.id ORDER BY b.is_main DESC, b.code, b.id",
        {"start": start, "end": end},
        convert=branch_summary_from_row,
    )


def provider_summary(
    store: Store, *, from_date: str | None = None, to_date: str | None = None
) -> list[ProviderSummary]:
    """Arrangements per provider, unnamed last, busiest first."""
    start, end = optional_period_bounds(from_date, to_date)
    return fetch_results(
        store,
        "SELECT c.provider_name, COUNT(*) AS arrangements,"  # noqa: S608 - closed literals
        " COALESCE(SUM(c.status = 'arranged'), 0) AS arranged,"
        " COALESCE(SUM(c.status = 'collected_by_provider'), 0)"
        " AS collected_by_provider,"
        " COALESCE(SUM(c.status = 'cremated'), 0) AS cremated,"
        " COALESCE(SUM(c.status = 'ashes_returned'), 0) AS ashes_returned,"
        " COALESCE(SUM(c.status = 'completed'), 0) AS completed,"
        + _CREMATION_COUNTS
        + " COALESCE(SUM(c.fee_cents), 0) AS fees_cents"
        " FROM body_care_arrangements c"
        " WHERE (:start IS NULL OR (c.arranged_at >= :start"
        " AND c.arranged_at < :end))"
        " GROUP BY c.provider_name"
        " ORDER BY c.provider_name IS NULL, arrangements DESC, c.provider_name",
        {"start": start, "end": end},
        convert=provider_summary_from_row,
    )


def death_summary(
    store: Store, *, from_date: str | None = None, to_date: str | None = None
) -> list[DeathSummaryRow]:
    """Deaths per branch and manner, zero rows included, main first."""
    start, end = optional_period_bounds(from_date, to_date)
    manners = " UNION ALL ".join(
        f"SELECT {index} AS ord, '{manner}' AS manner" for index, manner in enumerate(MANNERS)
    )
    return fetch_results(
        store,
        # Manner literals are the closed MANNERS tuple, never input.
        "SELECT b.id AS branch_id, b.code AS branch_code, m.manner,"  # noqa: S608
        " COUNT(d.id) AS deaths FROM branches b"
        f" CROSS JOIN ({manners}) m"
        " LEFT JOIN death_records d ON d.branch_id = b.id AND d.manner = m.manner"
        " AND (:start IS NULL OR (d.died_at >= :start AND d.died_at < :end))"
        " GROUP BY b.id, m.manner ORDER BY b.is_main DESC, b.code, b.id, m.ord",
        {"start": start, "end": end},
        convert=death_summary_from_row,
    )


# One UNION ALL over the six booking kinds a deceased animal can
# still hold: open (non-terminal) rows starting after both the death
# and the as-of instant. Branch codes come from each booking's room,
# kennel, area or dispatching branch; tele consults may have none.
_FUTURE_BOOKINGS = """
SELECT * FROM (
  SELECT 'appointment' AS booking_kind, x.id AS booking_id, x.animal_id,
    a.name AS animal_name, d.id AS death_record_id, d.died_at, d.manner,
    x.starts_at, x.status, br.id AS branch_id, br.code AS branch_code
    FROM appointments x JOIN death_records d ON d.animal_id = x.animal_id
    JOIN animals a ON a.id = x.animal_id JOIN rooms r ON r.id = x.room_id
    JOIN branches br ON br.id = r.branch_id
    WHERE x.status IN ('booked', 'checked_in')
  UNION ALL
  SELECT 'boarding', x.id, x.animal_id, a.name, d.id, d.died_at, d.manner,
    x.starts_at, x.status, br.id, br.code
    FROM boarding_stays x JOIN death_records d ON d.animal_id = x.animal_id
    JOIN animals a ON a.id = x.animal_id JOIN kennels k ON k.id = x.kennel_id
    JOIN branches br ON br.id = k.branch_id
    WHERE x.status IN ('reserved', 'checked_in')
  UNION ALL
  SELECT 'service_booking', x.id, x.animal_id, a.name, d.id, d.died_at, d.manner,
    x.starts_at, x.status, br.id, br.code
    FROM service_bookings x JOIN death_records d ON d.animal_id = x.animal_id
    JOIN animals a ON a.id = x.animal_id
    JOIN service_areas ar ON ar.id = x.area_id
    JOIN branches br ON br.id = ar.branch_id
    WHERE x.status IN ('booked', 'checked_in')
  UNION ALL
  SELECT 'tele_consult', x.id, x.animal_id, a.name, d.id, d.died_at, d.manner,
    x.starts_at, x.status, br.id, br.code
    FROM tele_consults x JOIN death_records d ON d.animal_id = x.animal_id
    JOIN animals a ON a.id = x.animal_id
    LEFT JOIN branches br ON br.id = x.branch_id
    WHERE x.status IN ('scheduled', 'consent_pending', 'ready')
  UNION ALL
  SELECT 'home_visit', x.id, x.animal_id, a.name, d.id, d.died_at, d.manner,
    x.scheduled_start, x.status, br.id, br.code
    FROM home_visits x JOIN death_records d ON d.animal_id = x.animal_id
    JOIN animals a ON a.id = x.animal_id JOIN branches br ON br.id = x.branch_id
    WHERE x.status IN ('scheduled', 'en_route')
  UNION ALL
  SELECT 'surgery', x.id, x.animal_id, a.name, d.id, d.died_at, d.manner,
    x.starts_at, x.status, br.id, br.code
    FROM surgery_cases x JOIN death_records d ON d.animal_id = x.animal_id
    JOIN animals a ON a.id = x.animal_id JOIN rooms r ON r.id = x.theatre_room_id
    JOIN branches br ON br.id = r.branch_id
    WHERE x.status IN ('scheduled', 'postponed')
) WHERE starts_at > died_at AND starts_at > :as_of
  AND (:animal IS NULL OR animal_id = :animal)
  ORDER BY starts_at, booking_kind, booking_id
"""


def future_bookings(
    store: Store,
    *,
    animal_id: int | None = None,
    as_of: str | None = None,
    limit: int | None = 200,
) -> list[FutureBooking]:
    """Open bookings still ahead for deceased animals, soonest first.

    Listed for the operator to cancel explicitly; recording a death
    never cancels anything by itself.
    """
    if animal_id is not None:
        get_animal(store, animal_id)
    stamp = instant_or_now(as_of, field="as of")
    params = {"animal": animal_id, "as_of": stamp}
    if limit is None:  # the quality probe judges every booking
        return fetch_results(store, _FUTURE_BOOKINGS, params, convert=future_booking_from_row)
    return fetch_limited(store, _FUTURE_BOOKINGS, params, future_booking_from_row, limit)
