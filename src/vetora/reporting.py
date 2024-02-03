"""Operational reporting: revenue, balances, utilisation and due lists.

Every report is set-based SQL aggregation over a validated period;
nothing loads whole tables into Python to add them up. Money stays in
integer cents, with a formatted twin for humans.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from vetora.branches import branch_filter_id
from vetora.common import row_dict
from vetora.errors import ValidationError
from vetora.money import format_cents
from vetora.store import Store
from vetora.surgery_reporting import surgery_day_counts
from vetora.vaccinations import vaccinations_due
from vetora.validation import format_instant, parse_date, period_bounds, utc_midnight


def revenue_report(store: Store, *, from_date: str, to_date: str) -> dict[str, Any]:
    start, end, _days = period_bounds(from_date, to_date)
    by_method = store.connection.execute(
        "SELECT method, COUNT(*) AS payments, SUM(amount_cents) AS amount_cents"
        " FROM payments WHERE paid_at >= ? AND paid_at < ?"
        " GROUP BY method ORDER BY method",
        (start, end),
    ).fetchall()
    by_day = store.connection.execute(
        "SELECT substr(paid_at, 1, 10) AS day, COUNT(*) AS payments,"
        " SUM(amount_cents) AS amount_cents FROM payments"
        " WHERE paid_at >= ? AND paid_at < ? GROUP BY day ORDER BY day",
        (start, end),
    ).fetchall()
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
        "by_method": [
            {**row_dict(row), "amount": format_cents(int(row["amount_cents"]))} for row in by_method
        ],
        "by_day": [
            {**row_dict(row), "amount": format_cents(int(row["amount_cents"]))} for row in by_day
        ],
    }


def outstanding_balances(store: Store, *, limit: int = 100) -> list[dict[str, Any]]:
    """Owners who owe money on issued invoices, largest balance first."""
    if limit <= 0:
        raise ValidationError("limit must be positive")
    rows = store.connection.execute(
        "SELECT o.id AS owner_id, o.full_name AS owner_name, o.email AS owner_email,"
        " COUNT(*) AS open_invoices, SUM(t.balance_cents) AS balance_cents"
        " FROM invoice_totals t JOIN owners o ON o.id = t.owner_id"
        " WHERE t.status IN ('issued', 'partially_paid')"
        " GROUP BY o.id, o.full_name, o.email"
        " HAVING balance_cents > 0 ORDER BY balance_cents DESC, o.id LIMIT ?",
        (limit,),
    ).fetchall()
    return [{**row_dict(row), "balance": format_cents(int(row["balance_cents"]))} for row in rows]


def utilisation_report(store: Store, *, from_date: str, to_date: str) -> dict[str, Any]:
    start, end, days = period_bounds(from_date, to_date)
    vets = store.connection.execute(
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
    ).fetchall()
    rooms = store.connection.execute(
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
    ).fetchall()
    kennels = store.connection.execute(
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
    ).fetchall()
    return {
        "from": from_date,
        "to": to_date,
        "days": days,
        "by_veterinarian": [row_dict(row) for row in vets],
        "by_room": [row_dict(row) for row in rooms],
        "by_kennel": [row_dict(row) for row in kennels],
    }


def clinical_report(store: Store, *, from_date: str, to_date: str) -> dict[str, Any]:
    start, end, _days = period_bounds(from_date, to_date)
    visits = store.connection.execute(
        "SELECT status, COUNT(*) AS total FROM visits"
        " WHERE started_at >= ? AND started_at < ? GROUP BY status ORDER BY status",
        (start, end),
    ).fetchall()
    diagnoses = store.connection.execute(
        "SELECT d.code, COUNT(*) AS total FROM diagnoses d"
        " JOIN visits v ON v.id = d.visit_id"
        " WHERE v.started_at >= ? AND v.started_at < ?"
        " GROUP BY d.code ORDER BY total DESC, d.code LIMIT 20",
        (start, end),
    ).fetchall()
    treatments = store.connection.execute(
        "SELECT t.kind, t.status, COUNT(*) AS total, SUM(t.quantity) AS quantity"
        " FROM treatments t JOIN visits v ON v.id = t.visit_id"
        " WHERE v.started_at >= ? AND v.started_at < ?"
        " GROUP BY t.kind, t.status ORDER BY t.kind, t.status",
        (start, end),
    ).fetchall()
    return {
        "from": from_date,
        "to": to_date,
        "visits_by_status": {row["status"]: int(row["total"]) for row in visits},
        "top_diagnoses": [row_dict(row) for row in diagnoses],
        "treatments": [row_dict(row) for row in treatments],
    }


def vaccination_report(store: Store, *, on_date: str, within_days: int = 30) -> dict[str, Any]:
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


def operations_summary(store: Store, *, on_date: str) -> dict[str, Any]:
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
    }


def daily_summary(store: Store, *, on_date: str) -> dict[str, Any]:
    """Counts by status and booked minutes per veterinarian for one UTC day."""
    start = utc_midnight(on_date)
    day_start, day_end = format_instant(start), format_instant(start + timedelta(days=1))
    status_rows = store.connection.execute(
        "SELECT status, COUNT(*) AS total FROM appointments"
        " WHERE starts_at >= ? AND starts_at < ? GROUP BY status ORDER BY status",
        (day_start, day_end),
    ).fetchall()
    vet_rows = store.connection.execute(
        "SELECT s.id AS veterinarian_id, s.full_name AS veterinarian_name,"
        " COUNT(*) AS appointments,"
        " SUM(CAST(ROUND((julianday(ap.ends_at) - julianday(ap.starts_at)) * 1440) AS INTEGER))"
        "   AS booked_minutes"
        " FROM appointments ap JOIN staff s ON s.id = ap.veterinarian_id"
        " WHERE ap.starts_at >= ? AND ap.starts_at < ?"
        " AND ap.status IN ('booked', 'checked_in', 'completed')"
        " GROUP BY s.id, s.full_name ORDER BY s.full_name, s.id",
        (day_start, day_end),
    ).fetchall()
    return {
        "date": on_date,
        "by_status": {row["status"]: int(row["total"]) for row in status_rows},
        "by_veterinarian": [dict(row) for row in vet_rows],
    }


def occupancy(
    store: Store, *, on_date: str, branch: str | int | None = None
) -> list[dict[str, Any]]:
    """Animals present per kennel on one UTC date, grouped in SQL."""
    start = utc_midnight(on_date)
    day_start = format_instant(start)
    day_end = format_instant(start + timedelta(days=1))
    branch_id = branch_filter_id(store, branch)
    rows = store.connection.execute(
        "SELECT k.id AS kennel_id, k.name AS kennel_name, k.capacity,"
        " br.code AS branch_code, COUNT(b.id) AS animals_present"
        " FROM kennels k JOIN branches br ON br.id = k.branch_id"
        " LEFT JOIN boarding_stays b"
        "   ON b.kennel_id = k.id AND b.status IN ('reserved', 'checked_in')"
        "   AND b.starts_at < ? AND b.ends_at > ?"
        " WHERE (? IS NULL OR k.branch_id = ?)"
        " GROUP BY k.id, k.name, k.capacity, br.code ORDER BY br.code, k.name, k.id",
        (day_end, day_start, branch_id, branch_id),
    ).fetchall()
    return [row_dict(row) for row in rows]
