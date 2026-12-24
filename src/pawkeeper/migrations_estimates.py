"""Treatment estimate and client consent schema (version 39).

An estimate is one branch's priced proposal for one animal's
treatment: a title, a validity date, the discount and tax rate in
the same integer cents and basis points an invoice carries, and an
optional deposit - a fixed amount or a percentage of the total in
basis points, never both. The client is derived from the animal,
never copied onto the estimate, so the estimate always names the
animal's current owner. The stored status is the lifecycle gate
(``draft``, ``sent``, ``accepted``, ``declined``, ``superseded``);
``expired`` is derived in the ``estimate_totals`` view from a sent
estimate past ``valid_until``, so no sweeper has to run. Lines are
immutable once sent: revising writes a new estimate and marks the
old one superseded by it (``superseded_by_id``). Conversion links
the one draft invoice an accepted estimate became.

A consent row is the client's recorded agreement to one estimate:
who accepted, over which channel, who recorded it and when, and the
exact consent text shown, snapshotted with its version and SHA-256
hash so what was agreed to can be proven later even if the template
moves on. At most one consent exists per estimate.

Money totals, the deposit due and its paid state are derived in the
``estimate_totals`` view from lines and the deposit fields, exactly
as ``invoice_totals`` derives invoice money, so they cannot drift
from the underlying rows. Deposit money itself is tracked on the
estimate (paid amount, method, reference, stamp) because a deposit
is taken before any invoice exists to pay against; conversion does
not move it, and the variance report names it beside the invoice.
"""

from __future__ import annotations

ESTIMATES_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        39,
        """
        CREATE TABLE estimates (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            title TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'sent', 'accepted',
                                  'declined', 'superseded')),
            valid_until TEXT NOT NULL,
            discount_cents INTEGER NOT NULL DEFAULT 0
                CHECK (discount_cents >= 0),
            tax_rate_bps INTEGER NOT NULL DEFAULT 0
                CHECK (tax_rate_bps BETWEEN 0 AND 10000),
            deposit_cents INTEGER
                CHECK (deposit_cents IS NULL OR deposit_cents >= 0),
            deposit_percent_bps INTEGER
                CHECK (deposit_percent_bps IS NULL
                       OR deposit_percent_bps BETWEEN 0 AND 10000),
            deposit_paid_cents INTEGER NOT NULL DEFAULT 0
                CHECK (deposit_paid_cents >= 0),
            deposit_method TEXT
                CHECK (deposit_method IS NULL
                       OR deposit_method IN ('cash', 'card', 'transfer', 'other')),
            deposit_reference TEXT,
            deposit_paid_at TEXT,
            sent_at TEXT,
            decided_at TEXT,
            decline_reason TEXT,
            superseded_by_id INTEGER REFERENCES estimates(id),
            converted_invoice_id INTEGER UNIQUE REFERENCES invoices(id),
            converted_at TEXT,
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (valid_until >= substr(created_at, 1, 10)),
            CHECK (deposit_cents IS NULL OR deposit_percent_bps IS NULL),
            CHECK ((deposit_paid_cents > 0) = (deposit_paid_at IS NOT NULL)),
            CHECK ((deposit_paid_cents > 0) = (deposit_method IS NOT NULL)),
            CHECK ((status = 'draft') = (sent_at IS NULL)
                   OR status = 'superseded'),
            CHECK (status NOT IN ('accepted', 'declined')
                   OR decided_at IS NOT NULL),
            CHECK ((status = 'declined') = (decline_reason IS NOT NULL)),
            CHECK ((status = 'superseded') = (superseded_by_id IS NOT NULL)),
            CHECK (superseded_by_id IS NULL OR superseded_by_id != id),
            CHECK ((converted_invoice_id IS NOT NULL)
                   = (converted_at IS NOT NULL)),
            CHECK (converted_invoice_id IS NULL OR status = 'accepted'),
            CHECK (decided_at IS NULL OR sent_at IS NULL
                   OR decided_at >= sent_at),
            CHECK (converted_at IS NULL OR decided_at IS NULL
                   OR converted_at >= decided_at)
        );
        CREATE INDEX estimate_animal_idx
            ON estimates(animal_id, status, id);
        CREATE INDEX estimate_branch_idx
            ON estimates(branch_id, status, valid_until, id);
        CREATE INDEX estimate_creator_idx
            ON estimates(created_by, status, id);
        CREATE TABLE estimate_lines (
            id INTEGER PRIMARY KEY,
            estimate_id INTEGER NOT NULL REFERENCES estimates(id),
            price_code TEXT,
            medicine_id INTEGER REFERENCES medicines(id),
            description TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 100000),
            unit_cents INTEGER NOT NULL CHECK (unit_cents >= 0),
            created_at TEXT NOT NULL,
            CHECK (price_code IS NULL OR medicine_id IS NULL)
        );
        CREATE INDEX estimate_line_estimate_idx
            ON estimate_lines(estimate_id, id);
        CREATE TABLE estimate_consents (
            id INTEGER PRIMARY KEY,
            estimate_id INTEGER NOT NULL UNIQUE REFERENCES estimates(id),
            accepted_by TEXT NOT NULL,
            channel TEXT NOT NULL
                CHECK (channel IN ('in_person', 'phone', 'email', 'portal')),
            recorded_by TEXT NOT NULL,
            recorded_at TEXT NOT NULL,
            consent_text_version TEXT NOT NULL,
            consent_text TEXT NOT NULL,
            consent_hash TEXT NOT NULL
                CHECK (length(consent_hash) = 64),
            notes TEXT
        );
        CREATE VIEW estimate_totals AS
        WITH line_totals AS (
            SELECT e.id,
                COALESCE(SUM(l.quantity * l.unit_cents), 0) AS subtotal_cents,
                COUNT(l.id) AS line_count
            FROM estimates e
            LEFT JOIN estimate_lines l ON l.estimate_id = e.id
            GROUP BY e.id
        ), taxed AS (
            SELECT e.*, lt.subtotal_cents, lt.line_count,
                lt.subtotal_cents - e.discount_cents AS taxable_cents,
                CAST(((lt.subtotal_cents - e.discount_cents) * e.tax_rate_bps
                      + 5000) / 10000 AS INTEGER) AS tax_cents
            FROM estimates e JOIN line_totals lt ON lt.id = e.id
        ), totalled AS (
            SELECT *, taxable_cents + tax_cents AS total_cents,
                CASE WHEN deposit_cents IS NOT NULL THEN deposit_cents
                     WHEN deposit_percent_bps IS NOT NULL THEN
                         CAST(((taxable_cents + tax_cents)
                               * deposit_percent_bps + 5000) / 10000
                              AS INTEGER)
                     ELSE 0 END AS deposit_due_cents
            FROM taxed
        )
        SELECT id, animal_id, branch_id, title, status,
            CASE WHEN status = 'sent' AND valid_until < date('now')
                 THEN 'expired' ELSE status END AS effective_status,
            valid_until, discount_cents, tax_rate_bps,
            subtotal_cents, taxable_cents, tax_cents, total_cents,
            line_count, deposit_cents, deposit_percent_bps,
            deposit_due_cents, deposit_paid_cents,
            deposit_due_cents - deposit_paid_cents AS deposit_balance_cents,
            CASE WHEN deposit_due_cents = 0 THEN 'none_required'
                 WHEN deposit_paid_cents = 0 THEN 'unpaid'
                 WHEN deposit_paid_cents < deposit_due_cents
                     THEN 'partially_paid'
                 ELSE 'paid' END AS deposit_status,
            deposit_method, deposit_reference, deposit_paid_at,
            sent_at, decided_at, decline_reason, superseded_by_id,
            converted_invoice_id, converted_at, notes,
            created_by, created_at
        FROM totalled;
        """,
    ),
)
