"""Diagnostic imaging schema migration (version 36).

A study is requested for one animal at one branch, optionally linked
to the visit that prompted it, and moves requested -> scheduled ->
performed -> reported -> closed (cancellation only before it is
performed, always with a reason; an urgent study may be performed
straight from requested, so a scheduled stamp is retained when one
exists but never invented). The status/stamp correspondence is
checked here as well as in the domain: performed stamps exist
exactly once the study has been performed, cancel stamps exactly
when it was cancelled. Sedation is a typed choice whose link note
(the anaesthesia record it points at) exists exactly when the
animal was sedated or anaesthetised, and an external provider is
named exactly when the study was referred out. The report is one
row per study: findings and impression are the report, a critical
flag demands a communication record (who was told, and when, never
before the report) before the study may close, and measurements
hang off the study one label at a time.

Version 36 also recreates ``invoice_totals`` so the view derives an
invoice's status from its ledger rows - draft and void stay the
stored lifecycle gates, issued/partially_paid/paid are computed
from balance and net payments in exactly one place, and no writer
maintains a second stored copy of that derivation.
"""

from __future__ import annotations

IMAGING_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        36,
        """
        CREATE TABLE imaging_studies (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            visit_id INTEGER REFERENCES visits(id),
            modality TEXT NOT NULL
                CHECK (modality IN ('radiography', 'ultrasound', 'ct',
                                    'mri', 'endoscopy')),
            body_region TEXT NOT NULL
                CHECK (body_region IN ('abdomen', 'thorax', 'head', 'neck',
                                       'spine', 'pelvis', 'forelimb',
                                       'hindlimb', 'whole_body', 'other')),
            indication TEXT NOT NULL,
            priority TEXT NOT NULL DEFAULT 'routine'
                CHECK (priority IN ('routine', 'urgent')),
            status TEXT NOT NULL DEFAULT 'requested'
                CHECK (status IN ('requested', 'scheduled', 'performed',
                                  'reported', 'closed', 'cancelled')),
            requested_by INTEGER NOT NULL REFERENCES staff(id),
            requested_at TEXT NOT NULL,
            scheduled_at TEXT,
            performed_by INTEGER REFERENCES staff(id),
            performed_at TEXT,
            sedation_type TEXT NOT NULL DEFAULT 'none'
                CHECK (sedation_type IN ('none', 'sedation',
                                         'general_anaesthesia')),
            sedation_notes TEXT,
            external_referral INTEGER NOT NULL DEFAULT 0
                CHECK (external_referral IN (0, 1)),
            external_provider TEXT,
            fee_cents INTEGER
                CHECK (fee_cents IS NULL
                       OR fee_cents BETWEEN 0 AND 10000000),
            cancel_reason TEXT,
            cancelled_at TEXT,
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (scheduled_at IS NULL OR scheduled_at >= requested_at),
            CHECK (status != 'scheduled' OR scheduled_at IS NOT NULL),
            CHECK ((status IN ('performed', 'reported', 'closed'))
                   = (performed_at IS NOT NULL)),
            CHECK ((performed_at IS NOT NULL) = (performed_by IS NOT NULL)),
            CHECK (performed_at IS NULL OR performed_at >= requested_at),
            CHECK ((status = 'cancelled') = (cancelled_at IS NOT NULL)),
            CHECK ((cancelled_at IS NOT NULL) = (cancel_reason IS NOT NULL)),
            CHECK (cancelled_at IS NULL OR cancelled_at >= requested_at),
            CHECK ((sedation_type != 'none') = (sedation_notes IS NOT NULL)),
            CHECK ((external_referral = 1) = (external_provider IS NOT NULL))
        );
        CREATE INDEX imaging_animal_idx
            ON imaging_studies(animal_id, requested_at, id);
        CREATE INDEX imaging_branch_idx
            ON imaging_studies(branch_id, modality, status, id);
        CREATE INDEX imaging_status_idx
            ON imaging_studies(status, performed_at, id);
        CREATE TABLE imaging_reports (
            id INTEGER PRIMARY KEY,
            study_id INTEGER NOT NULL UNIQUE REFERENCES imaging_studies(id),
            reporter_id INTEGER NOT NULL REFERENCES staff(id),
            reported_at TEXT NOT NULL,
            findings TEXT NOT NULL,
            impression TEXT NOT NULL,
            recommendation TEXT,
            critical INTEGER NOT NULL DEFAULT 0
                CHECK (critical IN (0, 1)),
            critical_communicated_to TEXT,
            critical_communicated_at TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((critical_communicated_to IS NOT NULL)
                   = (critical_communicated_at IS NOT NULL)),
            CHECK (critical_communicated_at IS NULL OR critical = 1),
            CHECK (critical_communicated_at IS NULL
                   OR critical_communicated_at >= reported_at)
        );
        CREATE INDEX imaging_report_critical_idx
            ON imaging_reports(critical, critical_communicated_at, id);
        CREATE TABLE imaging_measurements (
            id INTEGER PRIMARY KEY,
            study_id INTEGER NOT NULL REFERENCES imaging_studies(id),
            label TEXT NOT NULL,
            value REAL NOT NULL CHECK (value > 0),
            unit TEXT NOT NULL,
            recorded_by INTEGER NOT NULL REFERENCES staff(id),
            recorded_at TEXT NOT NULL,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (study_id, label)
        );
        CREATE INDEX imaging_measurement_study_idx
            ON imaging_measurements(study_id, id);
        DROP VIEW invoice_totals;
        CREATE VIEW invoice_totals AS
        WITH line_totals AS (
            SELECT i.id, i.owner_id, i.status AS stored_status,
                i.discount_cents, i.tax_rate_bps,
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
        ), balanced AS (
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
        """,
    ),
)
