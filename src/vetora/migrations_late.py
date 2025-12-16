"""Late schema migrations (versions 7 onwards): later feature eras.

Waitlist, care plans, credits/refunds, stock counts, actors,
laboratory and reminders. Append-only: never edit a shipped entry;
add the next version here. When this module nears the size cap,
start a new era module rather than growing it past the cap.
"""

from __future__ import annotations


# The invoice_totals view DDL, generated once for versions 9 and 36:
# 36 recreates the view deriving the issued-family status from the
# ledger, changing only the status column and the final SELECT, so
# the totals derivation itself must not be restated (and cannot
# drift). The generated version-9 SQL is byte-identical to the
# shipped migration; only its source representation is shared.
def invoice_totals_ddl(*, derive_status: bool) -> str:
    status_column = "i.status AS stored_status" if derive_status else "i.status"
    head = f"""        DROP VIEW invoice_totals;
        CREATE VIEW invoice_totals AS
        WITH line_totals AS (
            SELECT i.id, i.owner_id, {status_column}, i.discount_cents, i.tax_rate_bps,
                COALESCE((SELECT SUM(quantity * unit_cents) FROM invoice_lines
                          WHERE invoice_id = i.id), 0) AS subtotal_cents,
                COALESCE((SELECT SUM(amount_cents) FROM payments
                          WHERE invoice_id = i.id), 0) AS paid_cents,
                COALESCE((SELECT SUM(amount_cents) FROM credit_notes
                          WHERE invoice_id = i.id), 0) AS credited_cents,
                COALESCE((SELECT SUM(amount_cents) FROM refunds
                          WHERE invoice_id = i.id), 0) AS refunded_cents
            FROM invoices i
        ), taxed AS (
            SELECT *, subtotal_cents - discount_cents AS taxable_cents,
                CAST(((subtotal_cents - discount_cents) * tax_rate_bps + 5000) / 10000
                     AS INTEGER) AS tax_cents
            FROM line_totals
"""
    if not derive_status:
        return (
            head
            + """        )
        SELECT *, taxable_cents + tax_cents AS total_cents,
            taxable_cents + tax_cents - credited_cents
                - (paid_cents - refunded_cents) AS balance_cents
        FROM taxed;
"""
        )
    return (
        head
        + """        ), balanced AS (
            SELECT *, taxable_cents + tax_cents AS total_cents,
                taxable_cents + tax_cents - credited_cents
                    - (paid_cents - refunded_cents) AS balance_cents
            FROM taxed
        )
        SELECT id, owner_id,
            CASE WHEN stored_status IN ('draft', 'void') THEN stored_status
                 WHEN balance_cents <= 0 THEN 'paid'
                 WHEN paid_cents - refunded_cents > 0 THEN 'partially_paid'
                 ELSE 'issued' END AS status,
            discount_cents, tax_rate_bps, subtotal_cents, paid_cents,
            credited_cents, refunded_cents, taxable_cents, tax_cents,
            total_cents, balance_cents
        FROM balanced;
"""
    )


LATE_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        7,
        """
        CREATE TABLE waitlist_entries (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            veterinarian_id INTEGER REFERENCES staff(id),
            room_id INTEGER REFERENCES rooms(id),
            earliest_at TEXT NOT NULL,
            latest_at TEXT NOT NULL,
            duration_minutes INTEGER NOT NULL
                CHECK (duration_minutes >= 5 AND duration_minutes <= 720),
            reason TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'waiting'
                CHECK (status IN ('waiting', 'booked', 'cancelled', 'expired')),
            appointment_id INTEGER REFERENCES appointments(id),
            created_at TEXT NOT NULL,
            CHECK (latest_at > earliest_at)
        );
        CREATE INDEX waitlist_status_idx
            ON waitlist_entries(status, earliest_at, id);
        """,
    ),
    (
        8,
        """
        CREATE TABLE care_plans (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            kind TEXT NOT NULL CHECK (kind IN ('vaccination', 'treatment', 'checkup', 'other')),
            name TEXT NOT NULL,
            interval_days INTEGER NOT NULL CHECK (interval_days BETWEEN 1 AND 3650),
            starts_on TEXT NOT NULL,
            next_due_on TEXT NOT NULL,
            ends_on TEXT,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'paused', 'completed', 'cancelled')),
            price_code TEXT,
            notes TEXT,
            created_at TEXT NOT NULL,
            CHECK (ends_on IS NULL OR ends_on >= starts_on)
        );
        CREATE INDEX care_plans_due_idx ON care_plans(status, next_due_on);
        CREATE TABLE care_plan_events (
            id INTEGER PRIMARY KEY,
            plan_id INTEGER NOT NULL REFERENCES care_plans(id),
            completed_on TEXT NOT NULL,
            scheduled_on TEXT NOT NULL,
            next_due_on TEXT,
            occurrences_missed INTEGER NOT NULL DEFAULT 0,
            visit_id INTEGER REFERENCES visits(id),
            vaccination_id INTEGER REFERENCES vaccinations(id),
            notes TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX care_plan_events_plan_idx ON care_plan_events(plan_id, id);
        """,
    ),
    (
        9,
        """
        ALTER TABLE invoices ADD COLUMN boarding_stay_id INTEGER
            REFERENCES boarding_stays(id);
        CREATE UNIQUE INDEX invoices_boarding_stay_idx
            ON invoices(boarding_stay_id) WHERE boarding_stay_id IS NOT NULL;
        CREATE TABLE credit_notes (
            id INTEGER PRIMARY KEY,
            invoice_id INTEGER NOT NULL REFERENCES invoices(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            reason TEXT NOT NULL,
            reference TEXT UNIQUE,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX credit_notes_invoice_idx ON credit_notes(invoice_id);
        CREATE TABLE refunds (
            id INTEGER PRIMARY KEY,
            invoice_id INTEGER NOT NULL REFERENCES invoices(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            method TEXT NOT NULL CHECK (method IN ('cash', 'card', 'transfer', 'other')),
            reference TEXT UNIQUE,
            recorded_by TEXT NOT NULL,
            paid_at TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX refunds_invoice_idx ON refunds(invoice_id);
"""
        + invoice_totals_ddl(derive_status=False)
        + """        """,
    ),
    (
        10,
        """
        CREATE TABLE stock_counts (
            id INTEGER PRIMARY KEY,
            counted_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'completed', 'cancelled')),
            created_by TEXT NOT NULL,
            completed_by TEXT,
            created_at TEXT NOT NULL,
            completed_at TEXT
        );
        CREATE TABLE stock_count_lines (
            id INTEGER PRIMARY KEY,
            count_id INTEGER NOT NULL REFERENCES stock_counts(id),
            batch_id INTEGER NOT NULL REFERENCES medicine_batches(id),
            expected_quantity INTEGER NOT NULL CHECK (expected_quantity >= 0),
            counted_quantity INTEGER CHECK (counted_quantity >= 0),
            UNIQUE (count_id, batch_id)
        );
        CREATE INDEX stock_count_lines_count_idx ON stock_count_lines(count_id);
        """,
    ),
    (
        11,
        """
        CREATE TABLE actors (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            role TEXT NOT NULL CHECK (role IN
                ('admin', 'manager', 'receptionist', 'veterinarian', 'nurse', 'cashier')),
            staff_id INTEGER REFERENCES staff(id),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_at TEXT NOT NULL
        );
        CREATE TABLE clinic_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        """,
    ),
    (
        12,
        """
        CREATE UNIQUE INDEX invoices_visit_idx
            ON invoices(visit_id) WHERE visit_id IS NOT NULL;
        CREATE UNIQUE INDEX invoices_appointment_idx
            ON invoices(appointment_id) WHERE appointment_id IS NOT NULL;
        """,
    ),
    (
        13,
        """
        CREATE TABLE lab_orders (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            visit_id INTEGER REFERENCES visits(id),
            test_name TEXT NOT NULL,
            sample_type TEXT NOT NULL,
            priority TEXT NOT NULL DEFAULT 'routine'
                CHECK (priority IN ('routine', 'urgent')),
            status TEXT NOT NULL DEFAULT 'ordered'
                CHECK (status IN ('ordered', 'collected', 'resulted', 'cancelled')),
            ordered_by INTEGER NOT NULL REFERENCES staff(id),
            ordered_at TEXT NOT NULL,
            collected_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX lab_orders_status_idx ON lab_orders(status, ordered_at);
        CREATE TABLE lab_results (
            id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL REFERENCES lab_orders(id),
            analyte TEXT NOT NULL,
            value_text TEXT NOT NULL,
            numeric_value REAL,
            unit TEXT,
            reference_low REAL,
            reference_high REAL,
            flag TEXT NOT NULL DEFAULT 'normal'
                CHECK (flag IN ('normal', 'low', 'high', 'abnormal')),
            resulted_by INTEGER NOT NULL REFERENCES staff(id),
            resulted_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (order_id, analyte)
        );
        CREATE INDEX lab_results_flag_idx ON lab_results(flag, order_id);
        """,
    ),
    (
        14,
        """
        CREATE TABLE reminders (
            id INTEGER PRIMARY KEY,
            kind TEXT NOT NULL CHECK (kind IN
                ('appointment', 'vaccination', 'care_plan', 'invoice', 'lab_abnormal', 'custom')),
            entity TEXT NOT NULL,
            entity_id INTEGER NOT NULL,
            owner_id INTEGER REFERENCES owners(id),
            channel TEXT NOT NULL DEFAULT 'email'
                CHECK (channel IN ('email', 'sms', 'phone')),
            due_at TEXT NOT NULL,
            message TEXT NOT NULL,
            dedupe_key TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'sent', 'failed', 'cancelled')),
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            sent_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX reminders_status_idx ON reminders(status, due_at);
        """,
    ),
)
