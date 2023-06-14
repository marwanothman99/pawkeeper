"""Operational reporting: revenue, balances, utilisation and due lists.

Every report is set-based SQL aggregation over a validated period;
nothing loads whole tables into Python to add them up. Money stays in
integer cents, with a formatted twin for humans.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from vetora.common import row_dict
from vetora.errors import ValidationError
from vetora.money import format_cents
from vetora.store import Store
from vetora.vaccinations import vaccinations_due
from vetora.validation import format_instant, parse_date, parse_instant


def _period(from_date: str, to_date: str) -> tuple[str, str, int]:
    start = parse_date(from_date, field="from date")
    end = parse_date(to_date, field="to date")
    if end < start:
        raise ValidationError("to date must not be before from date")
    days = (end - start).days + 1
    if days > 366:
        raise ValidationError("reporting period must be at most 366 days")
    return (
        format_instant(parse_instant(f"{start.isoformat()}T00:00:00Z", field="from date")),
        format_instant(
            parse_instant(f"{end.isoformat()}T00:00:00Z", field="to date") + timedelta(days=1)
        ),
        days,
    )


def revenue_report(store: Store, *, from_date: str, to_date: str) -> dict[str, Any]:
    start, end, _days = _period(from_date, to_date)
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
    start, end, days = _period(from_date, to_date)
    vets = store.connection.execute(
        "SELECT s.id AS veterinarian_id, s.full_name AS veterinarian_name,"
        " COUNT(ap.id) AS appointments,"
        " COALESCE(SUM(CAST((julianday(ap.ends_at) - julianday(ap.starts_at)) * 1440"
        "                   AS INTEGER)), 0) AS booked_minutes,"
        " SUM(CASE WHEN ap.status = 'completed' THEN 1 ELSE 0 END) AS completed,"
        " SUM(CASE WHEN ap.status = 'no_show' THEN 1 ELSE 0 END) AS no_shows,"
        " SUM(CASE WHEN ap.status = 'cancelled' THEN 1 ELSE 0 END) AS cancelled"
        " FROM staff s LEFT JOIN appointments ap"
        "   ON ap.veterinarian_id = s.id AND ap.starts_at >= ? AND ap.starts_at < ?"
        " WHERE s.role = 'veterinarian'"
        " GROUP BY s.id, s.full_name ORDER BY s.full_name, s.id",
        (start, end),
    ).fetchall()
    rooms = store.connection.execute(
        "SELECT r.id AS room_id, r.name AS room_name, r.kind,"
        " COUNT(ap.id) AS appointments,"
        " COALESCE(SUM(CAST((julianday(ap.ends_at) - julianday(ap.starts_at)) * 1440"
        "                   AS INTEGER)), 0) AS booked_minutes"
        " FROM rooms r LEFT JOIN appointments ap"
        "   ON ap.room_id = r.id AND ap.starts_at >= ? AND ap.starts_at < ?"
        "   AND ap.status IN ('booked', 'checked_in', 'completed')"
        " GROUP BY r.id, r.name, r.kind ORDER BY r.name, r.id",
        (start, end),
    ).fetchall()
    kennels = store.connection.execute(
        "SELECT k.id AS kennel_id, k.name AS kennel_name, k.capacity,"
        " COUNT(b.id) AS stays,"
        " COALESCE(SUM(CAST(julianday(date(MIN(b.ends_at, ?)))"
        "                   - julianday(date(MAX(b.starts_at, ?)))"
        "                   AS INTEGER)), 0) AS animal_nights"
        " FROM kennels k LEFT JOIN boarding_stays b"
        "   ON b.kennel_id = k.id AND b.status IN ('reserved', 'checked_in', 'checked_out')"
        "   AND b.starts_at < ? AND b.ends_at > ?"
        " GROUP BY k.id, k.name, k.capacity ORDER BY k.name, k.id",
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
    start, end, _days = _period(from_date, to_date)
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
    due = vaccinations_due(store, on_or_before=horizon, limit=10000)
    overdue = [row for row in due if str(row["due_on"]) < today.isoformat()]
    due_soon = [row for row in due if str(row["due_on"]) >= today.isoformat()]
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
    day_start, day_end, _days = _period(on_date, on_date)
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
    balances = outstanding_balances(store, limit=10000)
    outstanding_row = store.connection.execute(
        "SELECT COALESCE(SUM(balance_cents), 0) AS outstanding_cents FROM invoice_totals"
        " WHERE status IN ('issued', 'partially_paid') AND balance_cents > 0"
    ).fetchone()
    outstanding = int(outstanding_row["outstanding_cents"])
    return {
        "date": on_date,
        "appointments_by_status": {row["status"]: int(row["total"]) for row in appointments},
        "animals_boarding": int(boarding["present"]),
        "revenue_cents": revenue["total_cents"],
        "revenue": revenue["total"],
        "owners_with_balances": len(balances),
        "outstanding_cents": outstanding,
        "outstanding": format_cents(outstanding),
        "medicines_at_or_below_reorder": int(low_stock["total"]),
    }
