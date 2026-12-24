"""Pharmacy reporting: refill-due list and dispensing summaries.

The refill-due list judges each active prescription with authorised
quantity remaining by when the animal runs out: the last fill's
dispensing date plus the whole days that fill lasts at the prescribed
daily quantity (``due_basis`` ``supply``), the issue date when no fill
has happened yet (``first_fill``), or - when no daily quantity was
prescribed - the prescription expiry (``expiry``). Prescriptions
already expired at the as-of date are excluded: they need a new
prescription, and the quality registry flags them separately. A
prescription linked to a chronic medication schedule carries the
schedule's adherence over the 30 days to the as-of date, flagging a
gap below the threshold in ``results_pharmacy`` so the refill
conversation is also the adherence conversation.

Summaries are set-based over an optional period: branch and medicine
rows count prescriptions issued in the period and the fills against
them dispensed in the period (zeroes included for every branch and
catalogued medicine); the prescriber summary counts prescriptions
issued in the period per veterinarian, with quantity dispensed in
the period against any of their prescriptions.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import TypeVar, cast

from pawkeeper.branches import branch_filter_id
from pawkeeper.common_summaries import fetch_branch_summary, fetch_dimension_summary, fetch_overdue
from pawkeeper.pharmacy import PRESCRIPTION_SELECT, get_prescription
from pawkeeper.pharmacy_dispensing import list_dispensing_events
from pawkeeper.pharmacy_refills import list_refill_requests
from pawkeeper.results_pharmacy import (
    ADHERENCE_GAP_PERCENT,
    PharmacyBranchSummary,
    PharmacyMedicineSummary,
    PharmacyPrescriberSummary,
    PrescriptionDetail,
    RefillDue,
    branch_summary_from_row,
    medicine_summary_from_row,
    prescriber_summary_from_row,
    refill_due_from_row,
)
from pawkeeper.store import Store
from pawkeeper.validation import optional_period_bounds, require_bounded_int

_LAST_FILL_QUANTITY = (
    "(SELECT quantity FROM dispensing_events"
    " WHERE prescription_id = c.id ORDER BY dispensed_at DESC, id DESC LIMIT 1)"
)
_DUE_ON = (
    "CASE WHEN c.quantity_per_day IS NOT NULL AND c.last_dispensed_at IS NOT NULL"
    " THEN date(substr(c.last_dispensed_at, 1, 10),"
    f" '+' || MAX(1, {_LAST_FILL_QUANTITY} / c.quantity_per_day) || ' days')"
    " WHEN c.quantity_per_day IS NOT NULL THEN substr(c.issued_at, 1, 10)"
    " ELSE c.expires_on END"
)
_DUE_BASIS = (
    "CASE WHEN c.quantity_per_day IS NULL THEN 'expiry'"
    " WHEN c.last_dispensed_at IS NULL THEN 'first_fill' ELSE 'supply' END"
)


def refill_due(
    store: Store,
    *,
    as_of: str | None = None,
    within_days: int = 7,
    branch: str | int | None = None,
    limit: int = 200,
) -> list[RefillDue]:
    """Active prescriptions running out within ``within_days`` of as-of."""
    within = require_bounded_int(within_days, field="within days", minimum=0, maximum=365)
    rows = fetch_overdue(
        store,
        # PRESCRIPTION_SELECT and the due expressions are closed literals.
        "SELECT c.*, " + _DUE_ON + " AS refill_due_on, " + _DUE_BASIS + " AS due_basis,"  # noqa: S608
        " adh.percent AS adherence_percent,"
        " (adh.percent IS NOT NULL AND adh.percent < :gap) AS adherence_gap"
        " FROM (" + PRESCRIPTION_SELECT + ") c"
        " LEFT JOIN (SELECT m.id AS schedule_id,"
        "   CASE WHEN COUNT(l.id) = 0 THEN NULL"
        "        ELSE ROUND(100.0 * SUM(l.taken) / COUNT(l.id), 2) END AS percent"
        "   FROM medication_schedules m"
        "   LEFT JOIN adherence_logs l ON l.schedule_id = m.id"
        "     AND l.due_on BETWEEN date(:today, '-29 days') AND :today"
        "   GROUP BY m.id) adh ON adh.schedule_id = c.schedule_id"
        " WHERE c.status = 'active' AND c.quantity_remaining > 0"
        " AND c.expires_on >= :today"
        " AND (:branch IS NULL OR c.branch_id = :branch)"
        " AND refill_due_on <= date(:today, '+' || :within || ' days')"
        " ORDER BY refill_due_on, c.id",
        {"within": within, "branch": branch_filter_id(store, branch), "gap": ADHERENCE_GAP_PERCENT},
        refill_due_from_row,
        as_of=as_of,
        limit=limit,
        due_field="refill_due_on",
        field="refill due on",
    )
    return cast(list[RefillDue], rows)


def prescription_detail(store: Store, prescription_id: int) -> PrescriptionDetail:
    """One prescription with its fills and refill requests."""
    return {
        "prescription": get_prescription(store, prescription_id),
        "dispensing_events": list_dispensing_events(store, prescription_id=prescription_id),
        "refill_requests": list_refill_requests(store, prescription_id=prescription_id),
    }


# The summary fragments every period summary shares: the active
# subset, the fill totals and the period-bounded joins, so a period
# means the same thing on each summary.
_ACTIVE = " COUNT(DISTINCT CASE WHEN p.status = 'active' THEN p.id END)" " AS active_prescriptions,"
_FILL_TOTALS = (
    " COUNT(DISTINCT e.id) AS dispensing_events,"
    " COALESCE(SUM(e.quantity), 0) AS quantity_dispensed,"
)
_ISSUED_IN_PERIOD = " AND (:start IS NULL OR (p.issued_at >= :start AND p.issued_at < :end))"
_DISPENSED_IN_PERIOD = (
    " AND (:start IS NULL OR (e.dispensed_at >= :start AND e.dispensed_at < :end))"
)
_FILL_JOIN = " LEFT JOIN dispensing_events e ON e.prescription_id = p.id" + _DISPENSED_IN_PERIOD
_MEDICINE_JOIN = " LEFT JOIN medicines m ON m.id = p.medicine_id"

_Summary = TypeVar("_Summary")


def _period_summary(
    store: Store,
    head: str,
    counts: str,
    join: str,
    group: str,
    convert: Callable[[sqlite3.Row], _Summary],
    from_date: str | None,
    to_date: str | None,
) -> list[_Summary]:
    """One period dimension summary: bounds validated and bound once."""
    start, end = optional_period_bounds(from_date, to_date)
    return fetch_dimension_summary(
        store, head, counts, join, group, {"start": start, "end": end}, convert
    )


def branch_summary(
    store: Store, *, from_date: str | None = None, to_date: str | None = None
) -> list[PharmacyBranchSummary]:
    """Prescriptions and fills per branch, zeroes included."""
    start, end = optional_period_bounds(from_date, to_date)
    return fetch_branch_summary(
        store,
        # Summary fragments are closed literals; bounds bind as parameters.
        " COUNT(DISTINCT p.id) AS prescriptions,"  # noqa: S608
        + _ACTIVE
        + _FILL_TOTALS
        + " COUNT(DISTINCT CASE WHEN m.controlled = 1 THEN e.id END)"
        " AS controlled_events,"
        " COUNT(DISTINCT CASE WHEN e.label_printed = 0 THEN e.id END)"
        " AS labels_not_printed,"
        " (SELECT COUNT(*) FROM refill_requests r"
        " JOIN prescriptions rp ON rp.id = r.prescription_id"
        " WHERE rp.branch_id = br.id AND r.status = 'pending')"
        " AS pending_refill_requests",
        " LEFT JOIN prescriptions p ON p.branch_id = br.id"
        + _ISSUED_IN_PERIOD
        + _FILL_JOIN
        + _MEDICINE_JOIN,
        {"start": start, "end": end},
        branch_summary_from_row,
    )


def medicine_summary(
    store: Store, *, from_date: str | None = None, to_date: str | None = None
) -> list[PharmacyMedicineSummary]:
    """Prescriptions and fills per catalogued medicine, zeroes included."""
    return _period_summary(
        store,
        # Summary fragments are closed literals; bounds bind as parameters.
        "SELECT m.id AS medicine_id, m.sku, m.name AS medicine_name, m.unit,",
        " m.controlled, COUNT(DISTINCT p.id) AS prescriptions,"
        + _FILL_TOTALS
        + " COUNT(DISTINCT p.animal_id) AS animals",
        " FROM medicines m LEFT JOIN prescriptions p ON p.medicine_id = m.id"
        + _ISSUED_IN_PERIOD
        + _FILL_JOIN,
        " GROUP BY m.id ORDER BY m.sku",
        medicine_summary_from_row,
        from_date,
        to_date,
    )


def prescriber_summary(
    store: Store, *, from_date: str | None = None, to_date: str | None = None
) -> list[PharmacyPrescriberSummary]:
    """Prescribing per veterinarian, zeroes included."""
    return _period_summary(
        store,
        # Summary fragments are closed literals; bounds bind as parameters.
        "SELECT s.id AS prescriber_id, s.full_name AS prescriber_name,",
        " br.code AS branch_code, COUNT(DISTINCT p.id) AS prescriptions,"  # noqa: S608
        + _ACTIVE
        + " COALESCE(SUM(p.quantity_prescribed * (p.repeats_authorised + 1)), 0)"
        " AS quantity_authorised,"
        " COALESCE((SELECT SUM(e.quantity) FROM dispensing_events e"
        " JOIN prescriptions ep ON ep.id = e.prescription_id"
        " WHERE ep.prescriber_id = s.id" + _DISPENSED_IN_PERIOD + "), 0) AS quantity_dispensed,"
        " COUNT(DISTINCT CASE WHEN m.controlled = 1 THEN p.id END)"
        " AS controlled_prescriptions",
        " FROM staff s JOIN branches br ON br.id = s.branch_id"
        " LEFT JOIN prescriptions p ON p.prescriber_id = s.id"
        + _ISSUED_IN_PERIOD
        + _MEDICINE_JOIN
        + " WHERE s.role = 'veterinarian'",
        " GROUP BY s.id ORDER BY s.full_name, s.id",
        prescriber_summary_from_row,
        from_date,
        to_date,
    )
