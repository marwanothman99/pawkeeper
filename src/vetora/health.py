"""Database health checks for container healthchecks and cron monitoring.

The report answers one question - can this database be trusted right now -
from SQLite's own integrity and foreign-key checks plus the schema version
this build expects. Counts are grouped in one query per table group, never
a query per row.
"""

from __future__ import annotations

from typing import Any

from vetora import __version__
from vetora.quality import quality_counts
from vetora.store import MIGRATIONS, Store

# One literal UNION ALL over the closed table list: no assembled
# SQL, and one round trip instead of a query per table.
_COUNTS_SQL = (
    "SELECT 'branches', COUNT(*) FROM branches "
    "UNION ALL SELECT 'owners', COUNT(*) FROM owners "
    "UNION ALL SELECT 'animals', COUNT(*) FROM animals "
    "UNION ALL SELECT 'staff', COUNT(*) FROM staff "
    "UNION ALL SELECT 'rooms', COUNT(*) FROM rooms "
    "UNION ALL SELECT 'appointments', COUNT(*) FROM appointments "
    "UNION ALL SELECT 'visits', COUNT(*) FROM visits "
    "UNION ALL SELECT 'vaccinations', COUNT(*) FROM vaccinations "
    "UNION ALL SELECT 'kennels', COUNT(*) FROM kennels "
    "UNION ALL SELECT 'medicine_batches', COUNT(*) FROM medicine_batches "
    "UNION ALL SELECT 'rota_weeks', COUNT(*) FROM rota_weeks "
    "UNION ALL SELECT 'shifts', COUNT(*) FROM shifts "
    "UNION ALL SELECT 'shift_swaps', COUNT(*) FROM shift_swaps "
    "UNION ALL SELECT 'surgery_procedures', COUNT(*) FROM surgery_procedures "
    "UNION ALL SELECT 'surgery_cases', COUNT(*) FROM surgery_cases "
    "UNION ALL SELECT 'anaesthesia_drugs', COUNT(*) FROM anaesthesia_drugs "
    "UNION ALL SELECT 'controlled_investigations', COUNT(*) FROM controlled_investigations "
    "UNION ALL SELECT 'controlled_signoffs', COUNT(*) FROM controlled_signoffs "
    "UNION ALL SELECT 'surgery_vitals', COUNT(*) FROM surgery_vitals "
    "UNION ALL SELECT 'surgery_complications', COUNT(*) FROM surgery_complications "
    "UNION ALL SELECT 'insurers', COUNT(*) FROM insurers "
    "UNION ALL SELECT 'policies', COUNT(*) FROM policies "
    "UNION ALL SELECT 'claims', COUNT(*) FROM claims "
    "UNION ALL SELECT 'service_areas', COUNT(*) FROM service_areas "
    "UNION ALL SELECT 'service_packages', COUNT(*) FROM service_packages "
    "UNION ALL SELECT 'package_purchases', COUNT(*) FROM package_purchases "
    "UNION ALL SELECT 'service_bookings', COUNT(*) FROM service_bookings "
    "UNION ALL SELECT 'nutrition_plans', COUNT(*) FROM nutrition_plans "
    "UNION ALL SELECT 'weight_entries', COUNT(*) FROM weight_entries "
    "UNION ALL SELECT 'plan_reviews', COUNT(*) FROM plan_reviews "
    "UNION ALL SELECT 'dental_charts', COUNT(*) FROM dental_charts "
    "UNION ALL SELECT 'tooth_findings', COUNT(*) FROM tooth_findings "
    "UNION ALL SELECT 'dental_treatments', COUNT(*) FROM dental_treatments "
    "UNION ALL SELECT 'tele_consults', COUNT(*) FROM tele_consults "
    "UNION ALL SELECT 'tele_consents', COUNT(*) FROM tele_consents "
    "UNION ALL SELECT 'tele_notes', COUNT(*) FROM tele_notes "
    "UNION ALL SELECT 'referrals', COUNT(*) FROM referrals "
    "UNION ALL SELECT 'referral_documents', COUNT(*) FROM referral_documents "
    "UNION ALL SELECT 'referral_notes', COUNT(*) FROM referral_notes "
    "UNION ALL SELECT 'owner_preferences', COUNT(*) FROM owner_preferences "
    "UNION ALL SELECT 'communication_consents', COUNT(*) FROM communication_consents "
    "UNION ALL SELECT 'communications', COUNT(*) FROM communications "
    "UNION ALL SELECT 'suppliers', COUNT(*) FROM suppliers "
    "UNION ALL SELECT 'purchase_orders', COUNT(*) FROM purchase_orders "
    "UNION ALL SELECT 'purchase_order_lines', COUNT(*) FROM purchase_order_lines "
    "UNION ALL SELECT 'pay_rates', COUNT(*) FROM pay_rates "
    "UNION ALL SELECT 'timesheet_periods', COUNT(*) FROM timesheet_periods "
    "UNION ALL SELECT 'timesheet_entries', COUNT(*) FROM timesheet_entries "
    "UNION ALL SELECT 'audit_log', COUNT(*) FROM audit_log "
)


def health_report(store: Store) -> dict[str, Any]:
    """Return status ``ok`` only when every check passes."""
    connection = store.connection
    integrity = [str(row[0]) for row in connection.execute("PRAGMA integrity_check").fetchall()]
    foreign_key_violations = len(connection.execute("PRAGMA foreign_key_check").fetchall())
    journal_mode = str(connection.execute("PRAGMA journal_mode").fetchone()[0])
    expected_schema = MIGRATIONS[-1][0]
    counts = {str(row[0]): int(row[1]) for row in connection.execute(_COUNTS_SQL)}
    # Data-quality counts ride along for monitoring, but they do not
    # degrade health: health answers "can this database be trusted",
    # quality answers "is the data in it tidy" - a stale appointment
    # must not fail a container healthcheck.
    quality = quality_counts(store)
    checks = {
        "integrity": integrity == ["ok"],
        "foreign_keys": foreign_key_violations == 0,
        "schema_current": store.schema_version == expected_schema,
    }
    return {
        "status": "ok" if all(checks.values()) else "degraded",
        "version": __version__,
        "database": str(store.path),
        "schema_version": store.schema_version,
        "expected_schema_version": expected_schema,
        "journal_mode": journal_mode,
        "integrity": integrity,
        "foreign_key_violations": foreign_key_violations,
        "checks": checks,
        **quality,
        "counts": counts,
    }
