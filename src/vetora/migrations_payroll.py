"""Payroll-hours schema migration (version 26).

A timesheet period is one branch's pay window. It moves open ->
submitted -> approved -> exported -> locked; who created, submitted
and approved it are separate columns so approval segregation is
auditable from the row itself, and the status checks keep the stamps
consistent with the state (a locked period was exported first).
Entries are minutes per staff member per day, either generated from a
rota shift (``source = 'rota'``, one entry per shift per period,
enforced by a partial unique index) or typed in by hand
(``source = 'manual'``, no shift). Pay rates are effective-dated
hourly cents per staff member; the rate in force on a work date is
the latest row effective on or before it.
"""

from __future__ import annotations

PAYROLL_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        26,
        """
        CREATE TABLE timesheet_periods (
            id INTEGER PRIMARY KEY,
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            starts_on TEXT NOT NULL,
            ends_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'submitted', 'approved',
                                  'exported', 'locked')),
            created_by TEXT NOT NULL,
            submitted_by TEXT,
            submitted_at TEXT,
            approved_by TEXT,
            approved_at TEXT,
            exported_at TEXT,
            created_at TEXT NOT NULL,
            CHECK (ends_on >= starts_on),
            CHECK ((submitted_by IS NULL) = (submitted_at IS NULL)),
            CHECK ((approved_by IS NULL) = (approved_at IS NULL)),
            CHECK (status = 'open' OR submitted_by IS NOT NULL),
            CHECK (status NOT IN ('approved', 'exported', 'locked')
                   OR approved_by IS NOT NULL),
            CHECK (status NOT IN ('exported', 'locked')
                   OR exported_at IS NOT NULL),
            UNIQUE (branch_id, starts_on, ends_on)
        );
        CREATE INDEX timesheet_periods_branch_idx
            ON timesheet_periods(branch_id, status, starts_on);
        CREATE TABLE timesheet_entries (
            id INTEGER PRIMARY KEY,
            period_id INTEGER NOT NULL REFERENCES timesheet_periods(id),
            staff_id INTEGER NOT NULL REFERENCES staff(id),
            shift_id INTEGER REFERENCES shifts(id),
            work_date TEXT NOT NULL,
            minutes INTEGER NOT NULL CHECK (minutes BETWEEN 1 AND 1440),
            kind TEXT NOT NULL DEFAULT 'regular'
                CHECK (kind IN ('regular', 'overtime', 'on_call', 'leave')),
            source TEXT NOT NULL
                CHECK (source IN ('rota', 'manual')),
            note TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((source = 'rota') = (shift_id IS NOT NULL))
        );
        CREATE UNIQUE INDEX timesheet_entries_shift_idx
            ON timesheet_entries(period_id, shift_id)
            WHERE shift_id IS NOT NULL;
        CREATE INDEX timesheet_entries_period_idx
            ON timesheet_entries(period_id, staff_id, work_date);
        CREATE TABLE pay_rates (
            id INTEGER PRIMARY KEY,
            staff_id INTEGER NOT NULL REFERENCES staff(id),
            hourly_cents INTEGER NOT NULL
                CHECK (hourly_cents BETWEEN 1 AND 1000000),
            effective_from TEXT NOT NULL,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (staff_id, effective_from)
        );
        CREATE INDEX pay_rates_staff_idx
            ON pay_rates(staff_id, effective_from);
        """,
    ),
)
