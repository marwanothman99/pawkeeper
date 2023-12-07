"""Surgery schema migrations (versions 18 onwards).

Migration 18 adds the procedure catalogue, surgery cases with their
pre-op checklist and lifecycle stamps, the anaesthesia record (planned
and administered protocol drugs, vitals observations, complications),
and the links that tie a case to the rest of the practice: an invoice
can belong to one surgery case, a stock movement can name the case it
was dispensed for, and the reminder outbox gains surgery kinds (the
table is rebuilt to widen its CHECK, as in migration 17). Dose and
concentration decimals are stored as exact text, never floats.
"""

from __future__ import annotations

SURGERY_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        18,
        """
        CREATE TABLE surgery_procedures (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            typical_duration_minutes INTEGER NOT NULL
                CHECK (typical_duration_minutes >= 5
                       AND typical_duration_minutes <= 720),
            price_code TEXT REFERENCES price_items(code),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_at TEXT NOT NULL
        );
        CREATE TABLE surgery_cases (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            procedure_id INTEGER NOT NULL REFERENCES surgery_procedures(id),
            surgeon_id INTEGER NOT NULL REFERENCES staff(id),
            anaesthetist_id INTEGER NOT NULL REFERENCES staff(id),
            theatre_room_id INTEGER NOT NULL REFERENCES rooms(id),
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL CHECK (ends_at > starts_at),
            status TEXT NOT NULL DEFAULT 'scheduled'
                CHECK (status IN ('scheduled', 'admitted', 'anaesthetised',
                                  'in_progress', 'recovery', 'discharged',
                                  'cancelled', 'postponed')),
            fasting_confirmed INTEGER NOT NULL DEFAULT 0
                CHECK (fasting_confirmed IN (0, 1)),
            consent_signed INTEGER NOT NULL DEFAULT 0
                CHECK (consent_signed IN (0, 1)),
            bloodwork_done INTEGER NOT NULL DEFAULT 0
                CHECK (bloodwork_done IN (0, 1)),
            weight_grams INTEGER CHECK (weight_grams IS NULL OR weight_grams > 0),
            status_reason TEXT,
            post_op_instructions TEXT,
            outcome TEXT CHECK (outcome IS NULL
                                OR outcome IN ('recovered', 'complications')),
            follow_up_appointment_id INTEGER REFERENCES appointments(id),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            admitted_at TEXT,
            anaesthetised_at TEXT,
            in_progress_at TEXT,
            recovery_at TEXT,
            discharged_at TEXT,
            CHECK (surgeon_id != anaesthetist_id)
        );
        CREATE INDEX surgery_cases_window_idx
            ON surgery_cases(status, starts_at, ends_at);
        CREATE INDEX surgery_cases_animal_idx ON surgery_cases(animal_id, status);
        CREATE INDEX surgery_cases_theatre_idx
            ON surgery_cases(theatre_room_id, starts_at);
        CREATE TABLE anaesthesia_drugs (
            id INTEGER PRIMARY KEY,
            case_id INTEGER NOT NULL REFERENCES surgery_cases(id),
            medicine_id INTEGER NOT NULL REFERENCES medicines(id),
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'administered', 'cancelled')),
            dose_mg_per_kg TEXT NOT NULL,
            concentration_mg_per_ml TEXT,
            planned_dose_mg TEXT NOT NULL,
            planned_volume_ml TEXT,
            administered_dose_mg TEXT,
            quantity_units INTEGER NOT NULL DEFAULT 1 CHECK (quantity_units > 0),
            price_code TEXT REFERENCES price_items(code),
            administered_by TEXT,
            administered_at TEXT,
            witness TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX anaesthesia_drugs_case_idx ON anaesthesia_drugs(case_id, status);
        CREATE TABLE surgery_vitals (
            id INTEGER PRIMARY KEY,
            case_id INTEGER NOT NULL REFERENCES surgery_cases(id),
            recorded_at TEXT NOT NULL,
            heart_rate_bpm INTEGER CHECK (heart_rate_bpm IS NULL
                OR (heart_rate_bpm >= 10 AND heart_rate_bpm <= 300)),
            respiratory_rate INTEGER CHECK (respiratory_rate IS NULL
                OR (respiratory_rate >= 2 AND respiratory_rate <= 120)),
            spo2_percent INTEGER CHECK (spo2_percent IS NULL
                OR (spo2_percent >= 50 AND spo2_percent <= 100)),
            temperature_c_tenths INTEGER CHECK (temperature_c_tenths IS NULL
                OR (temperature_c_tenths >= 300 AND temperature_c_tenths <= 450)),
            systolic_bp INTEGER CHECK (systolic_bp IS NULL
                OR (systolic_bp >= 40 AND systolic_bp <= 300)),
            diastolic_bp INTEGER CHECK (diastolic_bp IS NULL
                OR (diastolic_bp >= 20 AND diastolic_bp <= 200)),
            recorded_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX surgery_vitals_case_idx ON surgery_vitals(case_id, recorded_at);
        CREATE TABLE surgery_complications (
            id INTEGER PRIMARY KEY,
            case_id INTEGER NOT NULL REFERENCES surgery_cases(id),
            recorded_at TEXT NOT NULL,
            severity TEXT NOT NULL
                CHECK (severity IN ('mild', 'moderate', 'severe', 'critical')),
            description TEXT NOT NULL,
            recorded_by TEXT NOT NULL,
            resolved_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX surgery_complications_case_idx
            ON surgery_complications(case_id, recorded_at);
        ALTER TABLE invoices ADD COLUMN surgery_case_id INTEGER
            REFERENCES surgery_cases(id);
        CREATE UNIQUE INDEX invoices_surgery_case_idx
            ON invoices(surgery_case_id) WHERE surgery_case_id IS NOT NULL;
        ALTER TABLE stock_movements ADD COLUMN surgery_case_id INTEGER
            REFERENCES surgery_cases(id);
        ALTER TABLE reminders RENAME TO reminders_old;
        CREATE TABLE reminders (
            id INTEGER PRIMARY KEY,
            kind TEXT NOT NULL CHECK (kind IN ('appointment', 'vaccination',
                'care_plan', 'invoice', 'lab_abnormal', 'policy_expiry',
                'surgery', 'surgery_followup', 'custom')),
            entity TEXT NOT NULL, entity_id INTEGER NOT NULL,
            owner_id INTEGER REFERENCES owners(id),
            channel TEXT NOT NULL DEFAULT 'email'
                CHECK (channel IN ('email', 'sms', 'phone')),
            due_at TEXT NOT NULL, message TEXT NOT NULL,
            dedupe_key TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'sent', 'failed', 'cancelled')),
            attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT,
            sent_at TEXT, created_at TEXT NOT NULL
        );
        INSERT INTO reminders (id, kind, entity, entity_id, owner_id, channel,
                               due_at, message, dedupe_key, status, attempts,
                               last_error, sent_at, created_at)
            SELECT id, kind, entity, entity_id, owner_id, channel,
                   due_at, message, dedupe_key, status, attempts,
                   last_error, sent_at, created_at FROM reminders_old;
        DROP TABLE reminders_old;
        CREATE INDEX reminders_status_idx ON reminders(status, due_at);
        """,
    ),
)
