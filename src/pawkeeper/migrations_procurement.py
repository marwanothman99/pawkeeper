"""Procurement schema migration (version 25).

Suppliers are reference data with a unique code and a lead time in
days. A purchase order belongs to one supplier and one branch and
moves draft -> submitted -> approved -> partially_received ->
received, or to cancelled before any goods arrive; who created,
submitted and approved it are separate columns so approval
segregation is auditable from the row itself. Lines are one per
medicine per order, costed in integer cents, with received quantity
never above ordered enforced in SQL as well as in the domain.
Medicines gain a nullable preferred supplier, the link the reorder
report and draft generation group by.
"""

from __future__ import annotations

PROCUREMENT_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        25,
        """
        CREATE TABLE suppliers (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            email TEXT,
            phone TEXT,
            lead_time_days INTEGER NOT NULL DEFAULT 0
                CHECK (lead_time_days BETWEEN 0 AND 365),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_at TEXT NOT NULL
        );
        CREATE INDEX suppliers_active_idx ON suppliers(active, code);
        ALTER TABLE medicines ADD COLUMN preferred_supplier_id
            INTEGER REFERENCES suppliers(id);
        CREATE INDEX medicines_preferred_supplier_idx
            ON medicines(preferred_supplier_id, sku);
        CREATE TABLE purchase_orders (
            id INTEGER PRIMARY KEY,
            supplier_id INTEGER NOT NULL REFERENCES suppliers(id),
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'submitted', 'approved',
                                  'partially_received', 'received',
                                  'cancelled')),
            created_by TEXT NOT NULL,
            submitted_by TEXT,
            submitted_at TEXT,
            approved_by TEXT,
            approved_at TEXT,
            expected_on TEXT,
            notes TEXT,
            created_at TEXT NOT NULL,
            CHECK ((submitted_by IS NULL) = (submitted_at IS NULL)),
            CHECK ((approved_by IS NULL) = (approved_at IS NULL)),
            CHECK (approved_by IS NULL OR submitted_by IS NOT NULL),
            CHECK (status NOT IN ('approved', 'partially_received',
                                  'received')
                   OR approved_by IS NOT NULL),
            CHECK (status != 'submitted' OR submitted_by IS NOT NULL)
        );
        CREATE INDEX purchase_orders_supplier_idx
            ON purchase_orders(supplier_id, status, id);
        CREATE INDEX purchase_orders_branch_idx
            ON purchase_orders(branch_id, status, id);
        CREATE TABLE purchase_order_lines (
            id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL REFERENCES purchase_orders(id),
            medicine_id INTEGER NOT NULL REFERENCES medicines(id),
            quantity_ordered INTEGER NOT NULL
                CHECK (quantity_ordered BETWEEN 1 AND 1000000),
            quantity_received INTEGER NOT NULL DEFAULT 0
                CHECK (quantity_received >= 0
                       AND quantity_received <= quantity_ordered),
            unit_cost_cents INTEGER NOT NULL
                CHECK (unit_cost_cents BETWEEN 1 AND 100000000),
            created_at TEXT NOT NULL,
            UNIQUE (order_id, medicine_id)
        );
        CREATE INDEX purchase_order_lines_medicine_idx
            ON purchase_order_lines(medicine_id, order_id);
        """,
    ),
)
