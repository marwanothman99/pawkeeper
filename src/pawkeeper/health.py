"""Database health checks for container healthchecks and cron monitoring.

The report answers one question - can this database be trusted right now -
from SQLite's own integrity and foreign-key checks plus the schema version
this build expects. Counts are grouped in one query per table group, never
a query per row.
"""

from __future__ import annotations

from typing import Any

from pawkeeper import __version__
from pawkeeper.quality import quality_counts
from pawkeeper.store import MIGRATIONS, Store

# One UNION ALL over the closed table list below: the identifiers are
# literals in this module, never user input, and one round trip
# replaces a query per table.
_COUNT_TABLES = (
    "branches",
    "owners",
    "animals",
    "staff",
    "rooms",
    "appointments",
    "visits",
    "vaccinations",
    "kennels",
    "medicine_batches",
    "rota_weeks",
    "shifts",
    "shift_swaps",
    "surgery_procedures",
    "surgery_cases",
    "anaesthesia_drugs",
    "controlled_investigations",
    "controlled_signoffs",
    "surgery_vitals",
    "surgery_complications",
    "insurers",
    "policies",
    "claims",
    "service_areas",
    "service_packages",
    "package_purchases",
    "service_bookings",
    "nutrition_plans",
    "weight_entries",
    "plan_reviews",
    "dental_charts",
    "tooth_findings",
    "dental_treatments",
    "chronic_conditions",
    "monitoring_readings",
    "medication_schedules",
    "adherence_logs",
    "flare_episodes",
    "screening_protocols",
    "protocol_items",
    "wellness_enrolments",
    "wellness_checks",
    "wellness_check_items",
    "parasite_treatments",
    "ward_cages",
    "admissions",
    "observation_charts",
    "fluid_orders",
    "fluid_plans",
    "fluid_administrations",
    "treatment_tasks",
    "discharge_summaries",
    "heat_cycles",
    "matings",
    "pregnancy_checks",
    "litters",
    "neonates",
    "behaviour_assessments",
    "training_plans",
    "training_sessions",
    "behaviour_incidents",
    "home_visits",
    "home_visit_outcomes",
    "euthanasia_records",
    "death_records",
    "body_care_arrangements",
    "condolence_communications",
    "imaging_studies",
    "imaging_reports",
    "imaging_measurements",
    "triage_assessments",
    "monitoring_charts",
    "monitoring_observations",
    "prescriptions",
    "dispensing_events",
    "dispensing_event_batches",
    "refill_requests",
    "estimates",
    "estimate_lines",
    "estimate_consents",
    "equipment_assets",
    "maintenance_schedules",
    "maintenance_records",
    "fault_reports",
    "temperature_logs",
    "staff_registrations",
    "cpd_records",
    "cpd_requirements",
    "health_plans",
    "plan_enrolments",
    "plan_payments",
    "plan_entitlement_usage",
    "complaints",
    "feedback_surveys",
    "incident_reports",
    "incident_actions",
    "certificate_requirements",
    "travel_certificates",
    "tele_consults",
    "tele_consents",
    "tele_notes",
    "referrals",
    "referral_documents",
    "referral_notes",
    "owner_preferences",
    "communication_consents",
    "communications",
    "suppliers",
    "purchase_orders",
    "purchase_order_lines",
    "pay_rates",
    "timesheet_periods",
    "timesheet_entries",
    "credit_accounts",
    "debt_chases",
    "payment_plans",
    "payment_plan_instalments",
    "audit_log",
)
_COUNTS_SQL = " UNION ALL ".join(
    f"SELECT '{table}', COUNT(*) FROM {table}"  # noqa: S608 - closed literal list
    for table in _COUNT_TABLES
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
