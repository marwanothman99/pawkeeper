"""Controlled-drug audit schema migrations (version 19 onwards).

Migration 19 adds the discrepancy investigation register (with its
notes timeline) and periodic reconciliation sign-offs for controlled
medicines. The register itself stays the stock movement ledger; these
tables record the human audit work done over it, so a variance found
by a stock count or a sign-off has a lifecycle instead of a shrug.
Quantities are integer units and money integer cents, as everywhere.
"""

from __future__ import annotations

CONTROLLED_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        19,
        """
        CREATE TABLE controlled_signoffs (
            id INTEGER PRIMARY KEY,
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            medicine_id INTEGER NOT NULL REFERENCES medicines(id),
            period_start TEXT NOT NULL,
            period_end TEXT NOT NULL CHECK (period_end >= period_start),
            counted_quantity INTEGER NOT NULL CHECK (counted_quantity >= 0),
            book_quantity INTEGER NOT NULL,
            variance_units INTEGER NOT NULL,
            unit_cents INTEGER NOT NULL CHECK (unit_cents >= 0),
            variance_cents INTEGER NOT NULL,
            counted_by TEXT NOT NULL,
            signed_by TEXT NOT NULL CHECK (signed_by != counted_by),
            created_at TEXT NOT NULL,
            UNIQUE (branch_id, medicine_id, period_start, period_end)
        );
        CREATE INDEX controlled_signoffs_branch_idx
            ON controlled_signoffs(branch_id, medicine_id, period_end);
        CREATE TABLE controlled_investigations (
            id INTEGER PRIMARY KEY,
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            medicine_id INTEGER NOT NULL REFERENCES medicines(id),
            source TEXT NOT NULL
                CHECK (source IN ('manual', 'stock_count', 'signoff')),
            stock_count_id INTEGER REFERENCES stock_counts(id),
            signoff_id INTEGER REFERENCES controlled_signoffs(id),
            variance_units INTEGER NOT NULL CHECK (variance_units != 0),
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'investigating', 'resolved', 'escalated')),
            opened_by TEXT NOT NULL,
            investigator TEXT,
            resolved_by TEXT,
            resolution TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            resolved_at TEXT,
            CHECK ((source = 'stock_count') = (stock_count_id IS NOT NULL)),
            CHECK ((source = 'signoff') = (signoff_id IS NOT NULL))
        );
        CREATE INDEX controlled_investigations_status_idx
            ON controlled_investigations(status, branch_id, medicine_id);
        CREATE TABLE controlled_investigation_notes (
            id INTEGER PRIMARY KEY,
            investigation_id INTEGER NOT NULL
                REFERENCES controlled_investigations(id),
            author TEXT NOT NULL,
            note TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX controlled_investigation_notes_idx
            ON controlled_investigation_notes(investigation_id, id);
        """,
    ),
)
