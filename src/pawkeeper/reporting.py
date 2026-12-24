"""Operational reporting: revenue, balances, utilisation and due lists.

Every report is set-based SQL aggregation over a validated period;
nothing loads whole tables into Python to add them up. Money stays in
integer cents, with a formatted twin for humans.
"""

from __future__ import annotations

from datetime import timedelta

from pawkeeper.common import fetch_results
from pawkeeper.errors import ValidationError
from pawkeeper.money import format_cents
from pawkeeper.quality import quality_counts
from pawkeeper.results_reporting import (
    ClinicalReport,
    OperationsSummary,
    OutstandingBalance,
    RevenueReport,
    UtilisationReport,
    VaccinationReport,
    diagnosis_count_from_row,
    kennel_utilisation_from_row,
    outstanding_balance_from_row,
    revenue_by_day_from_row,
    revenue_by_method_from_row,
    room_utilisation_from_row,
    treatment_count_from_row,
    vet_utilisation_from_row,
)
from pawkeeper.store import Store
from pawkeeper.surgery_reporting import surgery_day_counts
from pawkeeper.vaccinations import vaccinations_due
from pawkeeper.validation import parse_date, period_bounds, require_limit


def revenue_report(store: Store, *, from_date: str, to_date: str) -> RevenueReport:
    start, end, _days = period_bounds(from_date, to_date)
    by_method = fetch_results(
        store,
        "SELECT method, COUNT(*) AS payments, SUM(amount_cents) AS amount_cents"
        " FROM payments WHERE paid_at >= ? AND paid_at < ?"
        " GROUP BY method ORDER BY method",
        (start, end),
        convert=revenue_by_method_from_row,
    )
    by_day = fetch_results(
        store,
        "SELECT substr(paid_at, 1, 10) AS day, COUNT(*) AS payments,"
        " SUM(amount_cents) AS amount_cents FROM payments"
        " WHERE paid_at >= ? AND paid_at < ? GROUP BY day ORDER BY day",
        (start, end),
        convert=revenue_by_day_from_row,
    )
    total_row = store.connection.execute(
        "SELECT COALESCE(SUM(amount_cents), 0) AS total_cents FROM payments"
        " WHERE paid_at >= ? AND paid_at < ?",
        (start, end),
    ).fetchone()
    total = int(total_row["total_cents"])
    refund_row = store.connection.execute(
        "SELECT COALESCE(SUM(amount_cents), 0) AS refunded_cents FROM refunds"
        " WHERE paid_at >= ? AND paid_at < ?",
        (start, end),
    ).fetchone()
    refunded = int(refund_row["refunded_cents"])
    return {
        "from": from_date,
        "to": to_date,
        "total_cents": total,
        "total": format_cents(total),
        "refunded_cents": refunded,
        "refunded": format_cents(refunded),
        "net_cents": total - refunded,
        "net": format_cents(total - refunded),
        "by_method": by_method,
        "by_day": by_day,
    }


def outstanding_balances(store: Store, *, limit: int = 100) -> list[OutstandingBalance]:
    """Owners who owe money on issued invoices, largest balance first."""
    require_limit(limit)
    return fetch_results(
        store,
        "SELECT o.id AS owner_id, o.full_name AS owner_name, o.email AS owner_email,"
        " COUNT(*) AS open_invoices, SUM(t.balance_cents) AS balance_cents"
        " FROM invoice_totals t JOIN owners o ON o.id = t.owner_id"
        " WHERE t.status IN ('issued', 'partially_paid')"
        " GROUP BY o.id, o.full_name, o.email"
        " HAVING balance_cents > 0 ORDER BY balance_cents DESC, o.id LIMIT ?",
        (limit,),
        convert=outstanding_balance_from_row,
    )


def utilisation_report(store: Store, *, from_date: str, to_date: str) -> UtilisationReport:
    start, end, days = period_bounds(from_date, to_date)
    vets = fetch_results(
        store,
        "SELECT s.id AS veterinarian_id, s.full_name AS veterinarian_name,"
        " br.code AS branch_code,"
        " COUNT(ap.id) AS appointments,"
        " COALESCE(SUM(CAST(ROUND((julianday(ap.ends_at) - julianday(ap.starts_at)) * 1440)"
        "                   AS INTEGER)), 0) AS booked_minutes,"
        " SUM(CASE WHEN ap.status = 'completed' THEN 1 ELSE 0 END) AS completed,"
        " SUM(CASE WHEN ap.status = 'no_show' THEN 1 ELSE 0 END) AS no_shows,"
        " SUM(CASE WHEN ap.status = 'cancelled' THEN 1 ELSE 0 END) AS cancelled"
        " FROM staff s JOIN branches br ON br.id = s.branch_id"
        " LEFT JOIN appointments ap"
        "   ON ap.veterinarian_id = s.id AND ap.starts_at >= ? AND ap.starts_at < ?"
        " WHERE s.role = 'veterinarian'"
        " GROUP BY s.id, s.full_name, br.code ORDER BY s.full_name, s.id",
        (start, end),
        convert=vet_utilisation_from_row,
    )
    rooms = fetch_results(
        store,
        "SELECT r.id AS room_id, r.name AS room_name, r.kind, br.code AS branch_code,"
        " COUNT(ap.id) AS appointments,"
        " COALESCE(SUM(CAST(ROUND((julianday(ap.ends_at) - julianday(ap.starts_at)) * 1440)"
        "                   AS INTEGER)), 0) AS booked_minutes"
        " FROM rooms r JOIN branches br ON br.id = r.branch_id"
        " LEFT JOIN appointments ap"
        "   ON ap.room_id = r.id AND ap.starts_at >= ? AND ap.starts_at < ?"
        "   AND ap.status IN ('booked', 'checked_in', 'completed')"
        " GROUP BY r.id, r.name, r.kind, br.code ORDER BY br.code, r.name, r.id",
        (start, end),
        convert=room_utilisation_from_row,
    )
    kennels = fetch_results(
        store,
        "SELECT k.id AS kennel_id, k.name AS kennel_name, k.capacity,"
        " br.code AS branch_code,"
        " COUNT(b.id) AS stays,"
        " COALESCE(SUM(CAST(julianday(date(MIN(b.ends_at, ?)))"
        "                   - julianday(date(MAX(b.starts_at, ?)))"
        "                   AS INTEGER)), 0) AS animal_nights"
        " FROM kennels k JOIN branches br ON br.id = k.branch_id"
        " LEFT JOIN boarding_stays b"
        "   ON b.kennel_id = k.id AND b.status IN ('reserved', 'checked_in', 'checked_out')"
        "   AND b.starts_at < ? AND b.ends_at > ?"
        " GROUP BY k.id, k.name, k.capacity, br.code ORDER BY br.code, k.name, k.id",
        (end, start, end, start),
        convert=kennel_utilisation_from_row,
    )
    return {
        "from": from_date,
        "to": to_date,
        "days": days,
        "by_veterinarian": vets,
        "by_room": rooms,
        "by_kennel": kennels,
    }


def clinical_report(store: Store, *, from_date: str, to_date: str) -> ClinicalReport:
    start, end, _days = period_bounds(from_date, to_date)
    visits = store.connection.execute(
        "SELECT status, COUNT(*) AS total FROM visits"
        " WHERE started_at >= ? AND started_at < ? GROUP BY status ORDER BY status",
        (start, end),
    ).fetchall()
    diagnoses = fetch_results(
        store,
        "SELECT d.code, COUNT(*) AS total FROM diagnoses d"
        " JOIN visits v ON v.id = d.visit_id"
        " WHERE v.started_at >= ? AND v.started_at < ?"
        " GROUP BY d.code ORDER BY total DESC, d.code LIMIT 20",
        (start, end),
        convert=diagnosis_count_from_row,
    )
    treatments = fetch_results(
        store,
        "SELECT t.kind, t.status, COUNT(*) AS total, SUM(t.quantity) AS quantity"
        " FROM treatments t JOIN visits v ON v.id = t.visit_id"
        " WHERE v.started_at >= ? AND v.started_at < ?"
        " GROUP BY t.kind, t.status ORDER BY t.kind, t.status",
        (start, end),
        convert=treatment_count_from_row,
    )
    return {
        "from": from_date,
        "to": to_date,
        "visits_by_status": {row["status"]: int(row["total"]) for row in visits},
        "top_diagnoses": diagnoses,
        "treatments": treatments,
    }


def vaccination_report(store: Store, *, on_date: str, within_days: int = 30) -> VaccinationReport:
    today = parse_date(on_date, field="on date")
    if within_days < 0:
        raise ValidationError("within days must not be negative")
    horizon = (today + timedelta(days=within_days)).isoformat()
    # The overdue / due-soon split is a SQL window, not a Python pass
    # over a capped fetch that could silently drop rows past the cap.
    overdue = vaccinations_due(
        store, on_or_before=(today - timedelta(days=1)).isoformat(), limit=None
    )
    due_soon = vaccinations_due(store, on_or_before=horizon, limit=None, due_from=today.isoformat())
    return {
        "on": on_date,
        "within_days": within_days,
        "overdue": overdue,
        "due_soon": due_soon,
        "overdue_count": len(overdue),
        "due_soon_count": len(due_soon),
    }


def operations_summary(store: Store, *, on_date: str) -> OperationsSummary:
    """One-screen daily summary: appointments, boarding, money, stock."""
    day_start, day_end, _days = period_bounds(on_date, on_date)
    appointments = store.connection.execute(
        "SELECT status, COUNT(*) AS total FROM appointments"
        " WHERE starts_at >= ? AND starts_at < ? GROUP BY status ORDER BY status",
        (day_start, day_end),
    ).fetchall()
    boarding = store.connection.execute(
        "SELECT COUNT(*) AS present FROM boarding_stays"
        " WHERE status IN ('reserved', 'checked_in') AND starts_at < ? AND ends_at > ?",
        (day_end, day_start),
    ).fetchone()
    revenue = revenue_report(store, from_date=on_date, to_date=on_date)
    low_stock = store.connection.execute(
        "SELECT COUNT(*) AS total FROM medicines m WHERE"
        " COALESCE((SELECT SUM(quantity_on_hand) FROM medicine_batches"
        "           WHERE medicine_id = m.id AND expires_on >= ?), 0) <= m.reorder_level",
        (on_date,),
    ).fetchone()
    # One aggregate, not a capped owner list fetched only to count it:
    # the count must stay exact however many owners owe money.
    outstanding_row = store.connection.execute(
        "SELECT COUNT(DISTINCT owner_id) AS owners,"
        " COALESCE(SUM(balance_cents), 0) AS outstanding_cents FROM invoice_totals"
        " WHERE status IN ('issued', 'partially_paid') AND balance_cents > 0"
    ).fetchone()
    outstanding = int(outstanding_row["outstanding_cents"])
    insurance_row = store.connection.execute(
        "SELECT COUNT(*) AS open_claims,"
        " COALESCE(SUM(COALESCE(approved_cents, 0) - COALESCE((SELECT SUM(amount_cents)"
        "   FROM claim_payouts WHERE claim_id = claims.id), 0)), 0) AS approved_outstanding"
        " FROM claims WHERE status IN"
        " ('submitted', 'under_review', 'approved', 'partially_approved')"
    ).fetchone()
    expiring = store.connection.execute(
        "SELECT COUNT(*) AS total FROM policies WHERE status = 'active'"
        " AND ends_on >= ? AND ends_on <= date(?, '+30 days')",
        (on_date, on_date),
    ).fetchone()
    quality = quality_counts(store, as_of=day_end)
    controlled_row = store.connection.execute(
        "SELECT"
        " (SELECT COUNT(*) FROM controlled_investigations"
        "  WHERE status IN ('open', 'investigating', 'escalated'))"
        "   AS open_investigations,"
        " (SELECT COUNT(*) FROM controlled_signoffs"
        "  WHERE period_end >= date(?, '-30 days')) AS recent_signoffs",
        (on_date,),
    ).fetchone()
    return {
        "date": on_date,
        "appointments_by_status": {row["status"]: int(row["total"]) for row in appointments},
        "animals_boarding": int(boarding["present"]),
        "revenue_cents": revenue["total_cents"],
        "revenue": revenue["total"],
        "owners_with_balances": int(outstanding_row["owners"]),
        "outstanding_cents": outstanding,
        "outstanding": format_cents(outstanding),
        "medicines_at_or_below_reorder": int(low_stock["total"]),
        "insurance_open_claims": int(insurance_row["open_claims"]),
        "insurance_approved_outstanding_cents": int(insurance_row["approved_outstanding"]),
        "insurance_approved_outstanding": format_cents(int(insurance_row["approved_outstanding"])),
        "policies_expiring_within_30_days": int(expiring["total"]),
        "controlled_open_investigations": int(controlled_row["open_investigations"]),
        "controlled_signoffs_last_30_days": int(controlled_row["recent_signoffs"]),
        **surgery_day_counts(store, day_start=day_start, day_end=day_end),
        # Quality judged at the end of the summary day, so a summary
        # for a past date reports the staleness that date had reached.
        "quality_error_count": quality["quality_error_count"],
        "quality_warning_count": quality["quality_warning_count"],
        "quality_info_count": quality["quality_info_count"],
    }
