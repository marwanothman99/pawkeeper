"""Insurance schema migrations (versions 17 onwards): claims.

Migration 17 adds insurers, per-animal policies with pre-existing
condition exclusions, and claims built from invoice lines with a
document checklist and payout reconciliation. Two existing tables are
rebuilt to widen a CHECK: ``payments`` gains the ``insurance`` method
(a payout is a payment whose source is the insurer, linked from
``claim_payouts``) and ``reminders`` gains the ``policy_expiry`` kind.
Rebuilds rename aside, copy preserving ids and drop, under the same
foreign-key procedure as migration 15.
"""

from __future__ import annotations

INSURANCE_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        17,
        """
        CREATE TABLE insurers (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            email TEXT,
            phone TEXT,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_at TEXT NOT NULL
        );
        CREATE TABLE policies (
            id INTEGER PRIMARY KEY,
            insurer_id INTEGER NOT NULL REFERENCES insurers(id),
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            policy_number TEXT NOT NULL,
            coverage_percent INTEGER NOT NULL
                CHECK (coverage_percent >= 1 AND coverage_percent <= 100),
            annual_limit_cents INTEGER NOT NULL CHECK (annual_limit_cents > 0),
            deductible_cents INTEGER NOT NULL DEFAULT 0 CHECK (deductible_cents >= 0),
            excess_cents INTEGER NOT NULL DEFAULT 0 CHECK (excess_cents >= 0),
            copay_percent INTEGER NOT NULL DEFAULT 0
                CHECK (copay_percent >= 0 AND copay_percent <= 99),
            starts_on TEXT NOT NULL,
            ends_on TEXT NOT NULL CHECK (ends_on >= starts_on),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'lapsed', 'cancelled')),
            status_reason TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (insurer_id, policy_number)
        );
        CREATE INDEX policies_animal_idx ON policies(animal_id, status);
        CREATE INDEX policies_expiry_idx ON policies(status, ends_on);
        CREATE TABLE policy_exclusions (
            id INTEGER PRIMARY KEY,
            policy_id INTEGER NOT NULL REFERENCES policies(id),
            kind TEXT NOT NULL CHECK (kind IN ('diagnosis_code', 'text')),
            pattern TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (policy_id, kind, pattern)
        );
        CREATE TABLE claims (
            id INTEGER PRIMARY KEY,
            policy_id INTEGER NOT NULL REFERENCES policies(id),
            visit_id INTEGER REFERENCES visits(id),
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'submitted', 'under_review', 'approved',
                                  'partially_approved', 'denied', 'paid', 'closed')),
            incident_on TEXT NOT NULL,
            diagnosis_code TEXT,
            description TEXT NOT NULL,
            requires_lab INTEGER NOT NULL DEFAULT 0 CHECK (requires_lab IN (0, 1)),
            claimed_cents INTEGER NOT NULL DEFAULT 0 CHECK (claimed_cents >= 0),
            excluded_cents INTEGER NOT NULL DEFAULT 0 CHECK (excluded_cents >= 0),
            deductible_applied_cents INTEGER NOT NULL DEFAULT 0
                CHECK (deductible_applied_cents >= 0),
            excess_applied_cents INTEGER NOT NULL DEFAULT 0
                CHECK (excess_applied_cents >= 0),
            eligible_cents INTEGER NOT NULL DEFAULT 0 CHECK (eligible_cents >= 0),
            approved_cents INTEGER CHECK (approved_cents IS NULL OR approved_cents >= 0),
            denial_reason TEXT,
            created_by TEXT NOT NULL,
            submitted_by TEXT,
            submitted_at TEXT,
            reviewed_by TEXT,
            decided_by TEXT,
            decided_at TEXT,
            closed_by TEXT,
            closed_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX claims_policy_idx ON claims(policy_id, status);
        CREATE INDEX claims_status_idx ON claims(status, submitted_at);
        CREATE TABLE claim_lines (
            id INTEGER PRIMARY KEY,
            claim_id INTEGER NOT NULL REFERENCES claims(id),
            invoice_id INTEGER NOT NULL REFERENCES invoices(id),
            invoice_line_id INTEGER NOT NULL UNIQUE REFERENCES invoice_lines(id),
            description TEXT NOT NULL,
            amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
            excluded INTEGER NOT NULL DEFAULT 0 CHECK (excluded IN (0, 1)),
            exclusion_reason TEXT,
            eligible_cents INTEGER NOT NULL DEFAULT 0 CHECK (eligible_cents >= 0),
            created_at TEXT NOT NULL
        );
        CREATE INDEX claim_lines_claim_idx ON claim_lines(claim_id);
        CREATE TABLE claim_documents (
            id INTEGER PRIMARY KEY,
            claim_id INTEGER NOT NULL REFERENCES claims(id),
            kind TEXT NOT NULL
                CHECK (kind IN ('invoice', 'clinical_notes', 'lab_results', 'other')),
            reference TEXT NOT NULL,
            received_on TEXT NOT NULL,
            recorded_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (claim_id, kind, reference)
        );
        CREATE TABLE claim_payouts (
            id INTEGER PRIMARY KEY,
            claim_id INTEGER NOT NULL REFERENCES claims(id),
            invoice_id INTEGER NOT NULL REFERENCES invoices(id),
            payment_id INTEGER NOT NULL UNIQUE REFERENCES payments(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            recorded_by TEXT NOT NULL,
            paid_at TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX claim_payouts_claim_idx ON claim_payouts(claim_id);
        ALTER TABLE payments RENAME TO payments_old;
        CREATE TABLE payments (
            id INTEGER PRIMARY KEY,
            invoice_id INTEGER NOT NULL REFERENCES invoices(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            method TEXT NOT NULL
                CHECK (method IN ('cash', 'card', 'transfer', 'other', 'insurance')),
            reference TEXT UNIQUE,
            recorded_by TEXT NOT NULL,
            paid_at TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        INSERT INTO payments (id, invoice_id, amount_cents, method, reference,
                              recorded_by, paid_at, created_at)
            SELECT id, invoice_id, amount_cents, method, reference,
                   recorded_by, paid_at, created_at FROM payments_old;
        DROP TABLE payments_old;
        CREATE INDEX payments_invoice_idx ON payments(invoice_id);
        ALTER TABLE reminders RENAME TO reminders_old;
        CREATE TABLE reminders (
            id INTEGER PRIMARY KEY,
            kind TEXT NOT NULL CHECK (kind IN
                ('appointment', 'vaccination', 'care_plan', 'invoice',
                 'lab_abnormal', 'policy_expiry', 'custom')),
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
