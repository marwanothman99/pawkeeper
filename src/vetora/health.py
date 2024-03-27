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

_COUNTED_TABLES = (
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
    "audit_log",
)


def health_report(store: Store) -> dict[str, Any]:
    """Return status ``ok`` only when every check passes."""
    connection = store.connection
    integrity = [str(row[0]) for row in connection.execute("PRAGMA integrity_check").fetchall()]
    foreign_key_violations = len(connection.execute("PRAGMA foreign_key_check").fetchall())
    journal_mode = str(connection.execute("PRAGMA journal_mode").fetchone()[0])
    expected_schema = MIGRATIONS[-1][0]
    # Table names come from the closed tuple above, never from user input.
    counts = {
        table: int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])  # noqa: S608
        for table in _COUNTED_TABLES
    }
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
