"""Branches: the sites of a veterinary practice network.

A branch is a physical site with a short unique code. Rooms, kennels,
stock batches and stock counts belong to exactly one branch, and every
staff member has a home branch; owners and animals are network-wide,
so an animal registered at one site can be seen at another without
re-registering. Migration 15 seeds one main branch and backfills
everything that predates branches onto it, and commands that name no
branch mean the main branch, so a single-site practice sees no change.

The cross-branch rule is deliberately strict: an appointment's room
must be at the veterinarian's home branch. The one exception is a
branch that enforces its rota (``rota_enforced``, off by default):
there a published shift covering the appointment authorises a visiting
veterinarian, because the rota is the record of who works where. That
keeps "where did this happen" answerable from the room alone.

A branch is ``active`` or ``inactive``. Deactivation refuses while
future appointments, active boarding stays, open admissions,
open referrals (in either direction), open purchase orders, future
home visits or unexpired active prescriptions still depend on the site,
and the main branch cannot be deactivated at all, because it is the
default every branch-less command resolves to. Reactivation is always
allowed. The timezone is recorded for display and planning; instants
are still stored and compared in UTC everywhere.
"""

from __future__ import annotations

import re

from vetora.common import (
    audit_now,
    fetch_result,
    fetch_results,
    insert_or_conflict,
    now_iso,
)
from vetora.errors import InvalidStateError, ValidationError
from vetora.money import format_cents
from vetora.results import Room, StaffMember
from vetora.results_branches import (
    Branch,
    BranchSummary,
    branch_from_row,
    branch_summary_row_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_text,
    period_bounds,
    require_actor,
    require_choice,
    require_text,
)

BRANCH_STATUSES = ("active", "inactive")
MAIN_BRANCH_CODE = "MAIN"

_CODE = re.compile(r"^[A-Z0-9][A-Z0-9-]{0,15}$")
# IANA names are validated by shape only: resolving them needs a tz
# database the stdlib does not bundle on every platform, and nothing
# converts with this value yet, so a shape check is the honest guard.
_TIMEZONE = re.compile(r"^(UTC|[A-Za-z_]+(/[A-Za-z0-9_+-]+)+)$")

_SELECT = (
    "SELECT id, code, name, address, timezone, status, is_main, rota_enforced,"
    " created_at, deactivated_at FROM branches"
)


def _clean_code(code: str) -> str:
    cleaned = require_text(code, field="branch code", max_length=16).upper()
    if not _CODE.match(cleaned):
        raise ValidationError(
            "branch code must be 1-16 letters, digits or hyphens, starting"
            f" with a letter or digit, got {code!r}"
        )
    return cleaned


def create_branch(
    store: Store,
    *,
    actor: str,
    code: str,
    name: str,
    address: str | None = None,
    timezone: str = "UTC",
    status: str = "active",
    rota_enforced: bool = False,
) -> Branch:
    actor = require_actor(actor)
    clean_code = _clean_code(code)
    clean_name = require_text(name, field="branch name", max_length=120)
    clean_address = optional_text(address, field="address", max_length=300)
    clean_timezone = require_text(timezone, field="timezone", max_length=64)
    if not _TIMEZONE.match(clean_timezone):
        raise ValidationError(
            f"timezone must be an IANA name such as Europe/London or UTC, got {timezone!r}"
        )
    require_choice(status, BRANCH_STATUSES, field="status")
    with store.transaction():
        branch_id = insert_or_conflict(
            store,
            "INSERT INTO branches (code, name, address, timezone, status, is_main, rota_enforced,"
            " created_at, deactivated_at) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)",
            (
                clean_code,
                clean_name,
                clean_address,
                clean_timezone,
                status,
                1 if rota_enforced else 0,
                now_iso(),
                now_iso() if status == "inactive" else None,
            ),
            conflict=f"a branch with code {clean_code} already exists",
        )
        audit_now(store, actor, "create", "branch", branch_id, clean_code)
    return get_branch(store, branch_id)


def get_branch(store: Store, branch_id: int) -> Branch:
    if isinstance(branch_id, bool) or branch_id <= 0:
        raise ValidationError(f"branch id must be a positive id, got {branch_id}")
    return fetch_result(
        store,
        _SELECT + " WHERE id = ?",
        (branch_id,),
        missing=f"branch {branch_id} does not exist",
        convert=branch_from_row,
    )


def get_branch_by_code(store: Store, code: str) -> Branch:
    clean_code = _clean_code(code)
    return fetch_result(
        store,
        _SELECT + " WHERE code = ?",
        (clean_code,),
        missing=f"branch {clean_code} does not exist",
        convert=branch_from_row,
    )


def main_branch(store: Store) -> Branch:
    # Migration 15 seeds exactly one main branch; the missing message
    # covers a database whose seed row was removed by hand.
    return fetch_result(
        store,
        _SELECT + " WHERE is_main = 1",
        missing="no main branch is configured",
        convert=branch_from_row,
    )


def resolve_branch(store: Store, ref: str | int | None, *, require_active: bool = False) -> Branch:
    """The one branch lookup: ``None`` means main, an int is an id, a
    string is a code. ``require_active`` refuses an inactive site for
    work that would create new obligations there."""
    if ref is None:
        branch = main_branch(store)
    elif isinstance(ref, int):
        branch = get_branch(store, ref)
    else:
        branch = get_branch_by_code(store, ref)
    if require_active and branch["status"] != "active":
        raise InvalidStateError(f"branch {branch['code']} is inactive")
    return branch


def branch_filter_id(store: Store, branch: str | int | None) -> int | None:
    """A list filter's branch id, or ``None`` for every branch. Unlike
    ``resolve_branch`` this never defaults to MAIN: no filter means all."""
    return resolve_branch(store, branch)["id"] if branch is not None else None


def require_same_branch(
    staff: StaffMember,
    room: Room,
    *,
    role_label: str = "veterinarian",
    context: str = "appointments happen at the veterinarian's home branch",
) -> None:
    """The home-branch booking rule, shared by scheduling and surgery."""
    if staff["branch_id"] != room["branch_id"]:
        raise ValidationError(
            f"room {room['name']} is at branch {room['branch_code']} but"
            f" {role_label} {staff['id']} is based at branch"
            f" {staff['branch_code']}; {context}"
        )


def list_branches(store: Store, *, status: str | None = None) -> list[Branch]:
    require_choice(status, BRANCH_STATUSES, field="status")
    return fetch_results(
        store,
        _SELECT + " WHERE (? IS NULL OR status = ?) ORDER BY is_main DESC, code, id",
        (status, status),
        convert=branch_from_row,
    )


def _blocking_work(store: Store, branch_id: int) -> list[str]:
    """Future obligations that make deactivation a lie, counted in SQL."""
    now = now_iso()
    counts = store.connection.execute(
        "SELECT"
        " (SELECT COUNT(*) FROM appointments ap JOIN rooms r ON r.id = ap.room_id"
        "   WHERE r.branch_id = ? AND ap.status IN ('booked', 'checked_in')"
        "   AND ap.ends_at > ?) AS appointments,"
        " (SELECT COUNT(*) FROM boarding_stays b JOIN kennels k ON k.id = b.kennel_id"
        "   WHERE k.branch_id = ? AND b.status IN ('reserved', 'checked_in')"
        "   AND b.ends_at > ?) AS stays,"
        " (SELECT COUNT(*) FROM stock_counts"
        "   WHERE branch_id = ? AND status = 'open') AS open_counts,"
        " (SELECT COUNT(*) FROM shifts"
        "   WHERE branch_id = ? AND status IN ('planned', 'published')"
        "   AND ends_at > ?) AS shifts,"
        " (SELECT COUNT(*) FROM service_bookings s"
        "   JOIN service_areas ar ON ar.id = s.area_id"
        "   WHERE ar.branch_id = ? AND s.status IN ('booked', 'checked_in')"
        "   AND s.ends_at > ?) AS service_bookings,"
        " (SELECT COUNT(*) FROM surgery_cases c JOIN rooms r"
        "   ON r.id = c.theatre_room_id WHERE r.branch_id = ?"
        "   AND c.status IN ('scheduled', 'admitted', 'anaesthetised',"
        "                    'in_progress', 'recovery')"
        "   AND c.ends_at > ?) AS surgery_cases,"
        " (SELECT COUNT(*) FROM referrals"
        "   WHERE (from_branch_id = ? OR to_branch_id = ?)"
        "   AND status IN ('draft', 'sent', 'accepted', 'scheduled'))"
        " AS open_referrals,"
        " (SELECT COUNT(*) FROM purchase_orders"
        "   WHERE branch_id = ?"
        "   AND status IN ('draft', 'submitted', 'approved',"
        "                  'partially_received')) AS open_purchase_orders,"
        " (SELECT COUNT(*) FROM timesheet_periods"
        "   WHERE branch_id = ? AND status != 'locked') AS open_timesheets,"
        " (SELECT COUNT(*) FROM admissions a JOIN ward_cages c ON c.id = a.cage_id"
        "   WHERE c.branch_id = ?"
        "   AND a.status IN ('admitted', 'stable', 'critical')) AS open_admissions,"
        " (SELECT COUNT(*) FROM home_visits"
        "   WHERE branch_id = ?"
        "   AND status IN ('scheduled', 'en_route', 'in_progress')"
        "   AND scheduled_end > ?) AS home_visits,"
        " (SELECT COUNT(*) FROM imaging_studies"
        "   WHERE branch_id = ?"
        "   AND status IN ('requested', 'scheduled', 'performed', 'reported'))"
        " AS open_imaging,"
        " (SELECT COUNT(*) FROM triage_assessments"
        "   WHERE branch_id = ? AND disposition IS NULL)"
        " AS pending_triage,"
        " (SELECT COUNT(*) FROM monitoring_charts"
        "   WHERE branch_id = ? AND status = 'active')"
        " AS active_monitoring,"
        " (SELECT COUNT(*) FROM prescriptions"
        "   WHERE branch_id = ? AND status = 'active'"
        "   AND expires_on >= substr(?, 1, 10))"
        " AS active_prescriptions,"
        " (SELECT COUNT(*) FROM estimates"
        "   WHERE branch_id = ? AND status IN ('draft', 'sent', 'accepted'))"
        " AS open_estimates,"
        " (SELECT COUNT(*) FROM equipment_assets"
        "   WHERE branch_id = ? AND status = 'in_service')"
        " AS in_service_equipment",
        (branch_id, now) * 2
        + (branch_id, branch_id, now)
        + (branch_id, now) * 2
        + (branch_id, branch_id)
        + (branch_id, branch_id)
        + (branch_id,)
        + (branch_id, now)
        + (branch_id,) * 3
        + (branch_id, now)
        + (branch_id,)
        + (branch_id,),
    ).fetchone()
    labels = (
        ("appointments", "future appointment(s)"),
        ("stays", "active boarding stay(s)"),
        ("open_counts", "open stock count(s)"),
        ("shifts", "future rota shift(s)"),
        ("service_bookings", "active service booking(s)"),
        ("surgery_cases", "unfinished surgery case(s)"),
        ("open_referrals", "open referral(s)"),
        ("open_purchase_orders", "open purchase order(s)"),
        ("open_timesheets", "open timesheet period(s)"),
        ("open_admissions", "open admission(s)"),
        ("home_visits", "future home visit(s)"),
        ("open_imaging", "open imaging study(ies)"),
        ("pending_triage", "undispositioned triage assessment(s)"),
        ("active_monitoring", "active monitoring chart(s)"),
        ("active_prescriptions", "active prescription(s)"),
        ("open_estimates", "open estimate(s)"),
        ("in_service_equipment", "in-service equipment asset(s)"),
    )
    blockers = [f"{counts[key]} {label}" for key, label in labels if int(counts[key])]
    return blockers


def _set_status(store: Store, actor: str, branch: Branch, *, status: str) -> None:
    store.connection.execute(
        "UPDATE branches SET status = ?, deactivated_at = ? WHERE id = ?",
        (status, now_iso() if status == "inactive" else None, branch["id"]),
    )
    action = "deactivate" if status == "inactive" else "activate"
    audit_now(store, actor, action, "branch", branch["id"], branch["code"])


def deactivate_branch(store: Store, *, actor: str, ref: str | int) -> Branch:
    actor = require_actor(actor)
    with store.transaction():
        branch = resolve_branch(store, ref)
        if branch["is_main"]:
            raise InvalidStateError(
                "the main branch cannot be deactivated; it is the default"
                " branch for commands that name none"
            )
        if branch["status"] == "inactive":
            raise InvalidStateError(f"branch {branch['code']} is already inactive")
        blockers = _blocking_work(store, branch["id"])
        if blockers:
            raise InvalidStateError(
                f"branch {branch['code']} still has {' and '.join(blockers)};"
                " finish or cancel them before deactivating"
            )
        _set_status(store, actor, branch, status="inactive")
    return get_branch(store, branch["id"])


def activate_branch(store: Store, *, actor: str, ref: str | int) -> Branch:
    actor = require_actor(actor)
    with store.transaction():
        branch = resolve_branch(store, ref)
        if branch["status"] == "active":
            raise InvalidStateError(f"branch {branch['code']} is already active")
        _set_status(store, actor, branch, status="active")
    return get_branch(store, branch["id"])


def branch_summary(
    store: Store, *, from_date: str | None = None, to_date: str | None = None
) -> BranchSummary:
    """Per-branch counts, appointments, stays, stock and revenue.

    The period bounds appointments (by start), boarding stays (by
    overlap) and payments (by paid-at); without a period everything
    counts. Revenue is attributed through the invoice's appointment
    room, boarding kennel or visit, in that order; a payment on an
    invoice tied to none of those is reported as unattributed rather
    than silently assigned to the main branch.
    """
    if (from_date is None) != (to_date is None):
        raise ValidationError("give both --from and --to, or neither")
    start = end = None
    if from_date is not None and to_date is not None:
        start, end, _days = period_bounds(from_date, to_date)
    branches = fetch_results(
        store,
        "WITH invoice_branch AS ("
        " SELECT i.id AS invoice_id,"
        "  COALESCE(r.branch_id, k.branch_id, tr.branch_id, vr.branch_id,"
        "           s.branch_id) AS branch_id"
        " FROM invoices i"
        " LEFT JOIN appointments ap ON ap.id = i.appointment_id"
        " LEFT JOIN rooms r ON r.id = ap.room_id"
        " LEFT JOIN boarding_stays bs ON bs.id = i.boarding_stay_id"
        " LEFT JOIN kennels k ON k.id = bs.kennel_id"
        " LEFT JOIN surgery_cases sc ON sc.id = i.surgery_case_id"
        " LEFT JOIN rooms tr ON tr.id = sc.theatre_room_id"
        " LEFT JOIN visits v ON v.id = i.visit_id"
        " LEFT JOIN appointments vap ON vap.id = v.appointment_id"
        " LEFT JOIN rooms vr ON vr.id = vap.room_id"
        " LEFT JOIN staff s ON s.id = v.veterinarian_id"
        ")"
        " SELECT b.id AS branch_id, b.code, b.name, b.status, b.is_main,"
        "  (SELECT COUNT(*) FROM rooms WHERE branch_id = b.id) AS rooms,"
        "  (SELECT COUNT(*) FROM staff WHERE branch_id = b.id) AS staff,"
        "  (SELECT COUNT(*) FROM kennels WHERE branch_id = b.id) AS kennels,"
        "  (SELECT COUNT(*) FROM appointments ap JOIN rooms r ON r.id = ap.room_id"
        "    WHERE r.branch_id = b.id"
        "    AND (:start IS NULL OR (ap.starts_at >= :start"
        " AND ap.starts_at < :end))) AS appointments,"
        "  (SELECT COUNT(*) FROM appointments ap JOIN rooms r ON r.id = ap.room_id"
        "    WHERE r.branch_id = b.id AND ap.status = 'completed'"
        "    AND (:start IS NULL OR (ap.starts_at >= :start AND ap.starts_at < :end)))"
        "    AS completed_appointments,"
        "  (SELECT COUNT(*) FROM surgery_cases sc JOIN rooms tr"
        "    ON tr.id = sc.theatre_room_id WHERE tr.branch_id = b.id"
        "    AND (:start IS NULL OR (sc.starts_at >= :start AND sc.starts_at < :end)))"
        "    AS surgery_cases,"
        "  (SELECT COUNT(*) FROM boarding_stays bs JOIN kennels k ON k.id = bs.kennel_id"
        "    WHERE k.branch_id = b.id AND bs.status != 'cancelled'"
        "    AND (:start IS NULL OR (bs.starts_at < :end"
        " AND bs.ends_at > :start))) AS boarding_stays,"
        "  (SELECT COALESCE(SUM(quantity_on_hand), 0) FROM medicine_batches"
        "    WHERE branch_id = b.id) AS stock_units,"
        "  (SELECT COALESCE(SUM(p.amount_cents), 0) FROM payments p"
        "    JOIN invoice_branch ib ON ib.invoice_id = p.invoice_id"
        "    WHERE ib.branch_id = b.id"
        "    AND (:start IS NULL OR (p.paid_at >= :start AND p.paid_at < :end))) AS revenue_cents"
        " FROM branches b ORDER BY b.is_main DESC, b.code, b.id",
        {"start": start, "end": end},
        convert=branch_summary_row_from_row,
    )
    unattributed = store.connection.execute(
        "SELECT COALESCE(SUM(p.amount_cents), 0) AS cents FROM payments p"
        " JOIN invoices i ON i.id = p.invoice_id"
        " WHERE i.appointment_id IS NULL AND i.boarding_stay_id IS NULL"
        " AND i.surgery_case_id IS NULL AND i.visit_id IS NULL"
        " AND (:start IS NULL OR (p.paid_at >= :start AND p.paid_at < :end))",
        {"start": start, "end": end},
    ).fetchone()
    unattributed_cents = int(unattributed["cents"])
    return {
        "from": from_date,
        "to": to_date,
        "branches": branches,
        "unattributed_revenue_cents": unattributed_cents,
        "unattributed_revenue": format_cents(unattributed_cents),
    }
