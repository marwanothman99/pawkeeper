"""Staff registration and CPD schema (version 41).

A registration is one staff member's standing with one professional
body (the body is free text - practices answer to different
regulators in different places, so no closed list is baked in): the
registration number is unique per body across the network, because
the same number at the same body is the same credential, whoever
typed it. At most one registration per staff member and body is
active at a time (a partial unique index); lapsed and suspended
rows stay as the history behind the current one. ``renews_on`` is
the date standing must be renewed by, always after ``registered_on``.

CPD records are completed learning activities with exact hours in
tenths (1.5 hours is 15, never a float), categorised clinical,
management, welfare or other, with an optional evidence reference
(certificate id, course record) the practice can produce on audit.
A requirement is the target hours for one staff role in one
calendar year - the yardstick summaries and shortfall lists judge
against; no requirement row means no target was set, never a
silently assumed one.
"""

from __future__ import annotations

CPD_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        41,
        """
        CREATE TABLE staff_registrations (
            id INTEGER PRIMARY KEY,
            staff_id INTEGER NOT NULL REFERENCES staff(id),
            body TEXT NOT NULL,
            registration_number TEXT NOT NULL,
            registered_on TEXT NOT NULL,
            renews_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'lapsed', 'suspended')),
            status_reason TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (body, registration_number),
            CHECK (renews_on > registered_on),
            CHECK (status != 'suspended' OR status_reason IS NOT NULL),
            CHECK (status != 'active' OR status_reason IS NULL)
        );
        CREATE UNIQUE INDEX staff_registration_active_idx
            ON staff_registrations(staff_id, body) WHERE status = 'active';
        CREATE INDEX staff_registration_staff_idx
            ON staff_registrations(staff_id, status, renews_on, id);
        CREATE INDEX staff_registration_renewal_idx
            ON staff_registrations(status, renews_on, id);
        CREATE TABLE cpd_records (
            id INTEGER PRIMARY KEY,
            staff_id INTEGER NOT NULL REFERENCES staff(id),
            title TEXT NOT NULL,
            provider TEXT NOT NULL,
            completed_on TEXT NOT NULL,
            hours_tenths INTEGER NOT NULL
                CHECK (hours_tenths BETWEEN 1 AND 1000),
            category TEXT NOT NULL
                CHECK (category IN ('clinical', 'management',
                                    'welfare', 'other')),
            evidence_reference TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX cpd_record_staff_idx
            ON cpd_records(staff_id, completed_on, id);
        CREATE INDEX cpd_record_category_idx
            ON cpd_records(category, completed_on, id);
        CREATE TABLE cpd_requirements (
            id INTEGER PRIMARY KEY,
            role TEXT NOT NULL
                CHECK (role IN ('veterinarian', 'nurse', 'receptionist')),
            year INTEGER NOT NULL CHECK (year BETWEEN 2000 AND 2100),
            target_hours_tenths INTEGER NOT NULL
                CHECK (target_hours_tenths BETWEEN 1 AND 10000),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_by TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (role, year)
        );
        CREATE INDEX cpd_requirement_year_idx
            ON cpd_requirements(year, role, id);
        """,
    ),
)
