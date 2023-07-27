"""Append-only schema migrations.

Never edit a shipped entry; add the next version. ``Store`` checks the
versions are contiguous from 1 and applies each atomically.
"""

from __future__ import annotations

# Migrations are append-only: never edit a shipped entry, add the next one.
MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        1,
        """
        CREATE TABLE owners (
            id INTEGER PRIMARY KEY,
            full_name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            phone TEXT,
            address TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE animals (
            id INTEGER PRIMARY KEY,
            owner_id INTEGER NOT NULL REFERENCES owners(id),
            name TEXT NOT NULL,
            species TEXT NOT NULL,
            breed TEXT,
            sex TEXT NOT NULL CHECK (sex IN ('female', 'male', 'unknown')),
            neutered INTEGER NOT NULL DEFAULT 0 CHECK (neutered IN (0, 1)),
            birth_date TEXT,
            microchip TEXT UNIQUE,
            weight_grams INTEGER CHECK (weight_grams IS NULL OR weight_grams > 0),
            created_at TEXT NOT NULL
        );
        CREATE INDEX animals_owner_idx ON animals(owner_id);
        CREATE TABLE staff (
            id INTEGER PRIMARY KEY,
            full_name TEXT NOT NULL,
            role TEXT NOT NULL CHECK (role IN ('veterinarian', 'nurse', 'receptionist')),
            email TEXT NOT NULL UNIQUE,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_at TEXT NOT NULL
        );
        CREATE TABLE rooms (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL CHECK (kind IN ('consult', 'surgery', 'imaging', 'isolation')),
            created_at TEXT NOT NULL
        );
        CREATE TABLE appointments (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            veterinarian_id INTEGER NOT NULL REFERENCES staff(id),
            room_id INTEGER NOT NULL REFERENCES rooms(id),
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL,
            reason TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'booked'
                CHECK (status IN ('booked', 'checked_in', 'completed', 'cancelled', 'no_show')),
            created_at TEXT NOT NULL,
            CHECK (ends_at > starts_at)
        );
        CREATE INDEX appointments_vet_time_idx
            ON appointments(veterinarian_id, starts_at, ends_at);
        CREATE INDEX appointments_room_time_idx
            ON appointments(room_id, starts_at, ends_at);
        CREATE INDEX appointments_animal_time_idx
            ON appointments(animal_id, starts_at, ends_at);
        CREATE TABLE audit_log (
            id INTEGER PRIMARY KEY,
            actor TEXT NOT NULL,
            action TEXT NOT NULL,
            entity TEXT NOT NULL,
            entity_id INTEGER NOT NULL,
            detail TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX audit_entity_idx ON audit_log(entity, entity_id);
        """,
    ),
    (
        2,
        """
        CREATE TABLE visits (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            veterinarian_id INTEGER NOT NULL REFERENCES staff(id),
            appointment_id INTEGER UNIQUE REFERENCES appointments(id),
            started_at TEXT NOT NULL,
            ended_at TEXT,
            status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
            presenting_complaint TEXT NOT NULL,
            notes TEXT,
            weight_grams INTEGER CHECK (weight_grams IS NULL OR weight_grams > 0),
            created_at TEXT NOT NULL,
            CHECK (ended_at IS NULL OR ended_at >= started_at)
        );
        CREATE INDEX visits_animal_idx ON visits(animal_id, started_at);
        CREATE TABLE diagnoses (
            id INTEGER PRIMARY KEY,
            visit_id INTEGER NOT NULL REFERENCES visits(id),
            code TEXT NOT NULL,
            description TEXT NOT NULL,
            severity TEXT NOT NULL
                CHECK (severity IN ('mild', 'moderate', 'severe', 'critical')),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'resolved', 'ruled_out')),
            created_at TEXT NOT NULL,
            UNIQUE (visit_id, code)
        );
        CREATE TABLE treatments (
            id INTEGER PRIMARY KEY,
            visit_id INTEGER NOT NULL REFERENCES visits(id),
            kind TEXT NOT NULL
                CHECK (kind IN ('procedure', 'medication', 'surgery', 'imaging',
                                'laboratory', 'other')),
            description TEXT NOT NULL,
            price_code TEXT,
            quantity INTEGER NOT NULL DEFAULT 1 CHECK (quantity > 0),
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'done', 'cancelled')),
            performed_by INTEGER REFERENCES staff(id),
            performed_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX treatments_visit_idx ON treatments(visit_id, status);
        CREATE TABLE vaccinations (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            visit_id INTEGER REFERENCES visits(id),
            vaccine TEXT NOT NULL,
            batch TEXT,
            administered_on TEXT NOT NULL,
            due_on TEXT NOT NULL,
            administered_by INTEGER NOT NULL REFERENCES staff(id),
            created_at TEXT NOT NULL,
            CHECK (due_on > administered_on),
            UNIQUE (animal_id, vaccine, administered_on)
        );
        CREATE INDEX vaccinations_due_idx ON vaccinations(due_on, animal_id);
        """,
    ),
    (
        3,
        """
        CREATE TABLE price_items (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            unit_cents INTEGER NOT NULL CHECK (unit_cents >= 0),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_at TEXT NOT NULL
        );
        CREATE TABLE invoices (
            id INTEGER PRIMARY KEY,
            owner_id INTEGER NOT NULL REFERENCES owners(id),
            visit_id INTEGER REFERENCES visits(id),
            appointment_id INTEGER REFERENCES appointments(id),
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'issued', 'partially_paid', 'paid', 'void')),
            discount_cents INTEGER NOT NULL DEFAULT 0 CHECK (discount_cents >= 0),
            tax_rate_bps INTEGER NOT NULL DEFAULT 0
                CHECK (tax_rate_bps >= 0 AND tax_rate_bps <= 10000),
            created_by TEXT NOT NULL,
            issued_by TEXT,
            issued_at TEXT,
            void_reason TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX invoices_owner_idx ON invoices(owner_id, status);
        CREATE TABLE invoice_lines (
            id INTEGER PRIMARY KEY,
            invoice_id INTEGER NOT NULL REFERENCES invoices(id),
            price_code TEXT,
            description TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            unit_cents INTEGER NOT NULL CHECK (unit_cents >= 0),
            created_at TEXT NOT NULL
        );
        CREATE INDEX invoice_lines_invoice_idx ON invoice_lines(invoice_id);
        CREATE TABLE payments (
            id INTEGER PRIMARY KEY,
            invoice_id INTEGER NOT NULL REFERENCES invoices(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            method TEXT NOT NULL CHECK (method IN ('cash', 'card', 'transfer', 'other')),
            reference TEXT UNIQUE,
            recorded_by TEXT NOT NULL,
            paid_at TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX payments_invoice_idx ON payments(invoice_id);
        """,
    ),
    (
        4,
        """
        CREATE TABLE kennels (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            capacity INTEGER NOT NULL CHECK (capacity > 0),
            max_weight_grams INTEGER CHECK (max_weight_grams IS NULL OR max_weight_grams > 0),
            isolation INTEGER NOT NULL DEFAULT 0 CHECK (isolation IN (0, 1)),
            created_at TEXT NOT NULL
        );
        CREATE TABLE boarding_stays (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            kennel_id INTEGER NOT NULL REFERENCES kennels(id),
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'reserved'
                CHECK (status IN ('reserved', 'checked_in', 'checked_out', 'cancelled')),
            feeding_notes TEXT,
            medication_notes TEXT,
            checked_in_at TEXT,
            checked_out_at TEXT,
            created_at TEXT NOT NULL,
            CHECK (ends_at > starts_at)
        );
        CREATE INDEX boarding_kennel_time_idx
            ON boarding_stays(kennel_id, starts_at, ends_at);
        CREATE INDEX boarding_animal_time_idx
            ON boarding_stays(animal_id, starts_at, ends_at);
        """,
    ),
    (
        5,
        """
        CREATE TABLE medicines (
            id INTEGER PRIMARY KEY,
            sku TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            unit TEXT NOT NULL,
            controlled INTEGER NOT NULL DEFAULT 0 CHECK (controlled IN (0, 1)),
            reorder_level INTEGER NOT NULL DEFAULT 0 CHECK (reorder_level >= 0),
            created_at TEXT NOT NULL
        );
        CREATE TABLE medicine_batches (
            id INTEGER PRIMARY KEY,
            medicine_id INTEGER NOT NULL REFERENCES medicines(id),
            lot TEXT NOT NULL,
            expires_on TEXT NOT NULL,
            quantity_on_hand INTEGER NOT NULL DEFAULT 0 CHECK (quantity_on_hand >= 0),
            created_at TEXT NOT NULL,
            UNIQUE (medicine_id, lot)
        );
        CREATE INDEX medicine_batches_expiry_idx
            ON medicine_batches(medicine_id, expires_on);
        CREATE TABLE stock_movements (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER NOT NULL REFERENCES medicine_batches(id),
            kind TEXT NOT NULL
                CHECK (kind IN ('receive', 'dispense', 'adjust', 'waste', 'return')),
            quantity_delta INTEGER NOT NULL CHECK (quantity_delta != 0),
            balance_after INTEGER NOT NULL CHECK (balance_after >= 0),
            reason TEXT NOT NULL,
            actor TEXT NOT NULL,
            witness TEXT,
            animal_id INTEGER REFERENCES animals(id),
            visit_id INTEGER REFERENCES visits(id),
            created_at TEXT NOT NULL
        );
        CREATE INDEX stock_movements_batch_idx ON stock_movements(batch_id, id);
        """,
    ),
    (
        6,
        """
        CREATE VIEW invoice_totals AS
        WITH line_totals AS (
            SELECT i.id, i.owner_id, i.status, i.discount_cents, i.tax_rate_bps,
                COALESCE((SELECT SUM(quantity * unit_cents) FROM invoice_lines
                          WHERE invoice_id = i.id), 0) AS subtotal_cents,
                COALESCE((SELECT SUM(amount_cents) FROM payments
                          WHERE invoice_id = i.id), 0) AS paid_cents
            FROM invoices i
        ), taxed AS (
            SELECT *, subtotal_cents - discount_cents AS taxable_cents,
                CAST(((subtotal_cents - discount_cents) * tax_rate_bps + 5000) / 10000
                     AS INTEGER) AS tax_cents
            FROM line_totals
        )
        SELECT *, taxable_cents + tax_cents AS total_cents,
            taxable_cents + tax_cents - paid_cents AS balance_cents
        FROM taxed;
        """,
    ),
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
        DROP VIEW invoice_totals;
        CREATE VIEW invoice_totals AS
        WITH line_totals AS (
            SELECT i.id, i.owner_id, i.status, i.discount_cents, i.tax_rate_bps,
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
        )
        SELECT *, taxable_cents + tax_cents AS total_cents,
            taxable_cents + tax_cents - credited_cents
                - (paid_cents - refunded_cents) AS balance_cents
        FROM taxed;
        """,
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
