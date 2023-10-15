"""Network schema migrations (versions 15 onwards): branches, rotas.

Migration 15 turns the single clinic into a network: a ``branches``
table seeded with one main branch, and a ``branch_id`` on every
branch-scoped table (staff home branch, rooms, kennels, medicine
batches, stock counts), backfilled to the main branch so a database
from before branches existed keeps working untouched. Room and kennel
names become unique per branch instead of globally, and a medicine lot
is unique per branch, so the same lot can be held at two sites.

Tables are rebuilt (rename aside, create replacement, copy preserving
ids, drop old) because SQLite cannot change a uniqueness rule or add
a NOT NULL foreign key in place. ``Store`` applies migrations with
foreign keys off and ``legacy_alter_table`` on, then runs
``foreign_key_check`` before committing, which is SQLite's documented
procedure for exactly this rebuild. The ``DEFAULT 1`` on each new
``branch_id`` is the seeded main branch: it keeps pre-branch writers
working, while the domain layer always resolves a branch explicitly.

An appointment has no branch column of its own: its branch is its
room's branch, and a boarding stay's is its kennel's, so the branch of
a booking can never drift from the resource it occupies. Owners and
animals are network-wide and deliberately carry no branch.
"""

from __future__ import annotations

NETWORK_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        15,
        """
        CREATE TABLE branches (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            address TEXT,
            timezone TEXT NOT NULL DEFAULT 'UTC',
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'inactive')),
            is_main INTEGER NOT NULL DEFAULT 0 CHECK (is_main IN (0, 1)),
            created_at TEXT NOT NULL,
            deactivated_at TEXT
        );
        CREATE UNIQUE INDEX branches_one_main_idx
            ON branches(is_main) WHERE is_main = 1;
        INSERT INTO branches (id, code, name, timezone, status, is_main, created_at)
            VALUES (1, 'MAIN', 'Main branch', 'UTC', 'active', 1,
                    strftime('%Y-%m-%dT%H:%M:%SZ', 'now'));
        ALTER TABLE staff RENAME TO staff_old;
        CREATE TABLE staff (
            id INTEGER PRIMARY KEY,
            branch_id INTEGER NOT NULL DEFAULT 1 REFERENCES branches(id),
            full_name TEXT NOT NULL,
            role TEXT NOT NULL CHECK (role IN ('veterinarian', 'nurse', 'receptionist')),
            email TEXT NOT NULL UNIQUE,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_at TEXT NOT NULL
        );
        INSERT INTO staff (id, branch_id, full_name, role, email, active, created_at)
            SELECT id, 1, full_name, role, email, active, created_at FROM staff_old;
        DROP TABLE staff_old;
        CREATE INDEX staff_branch_idx ON staff(branch_id, role);
        ALTER TABLE rooms RENAME TO rooms_old;
        CREATE TABLE rooms (
            id INTEGER PRIMARY KEY,
            branch_id INTEGER NOT NULL DEFAULT 1 REFERENCES branches(id),
            name TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('consult', 'surgery', 'imaging', 'isolation')),
            created_at TEXT NOT NULL,
            UNIQUE (branch_id, name)
        );
        INSERT INTO rooms (id, branch_id, name, kind, created_at)
            SELECT id, 1, name, kind, created_at FROM rooms_old;
        DROP TABLE rooms_old;
        CREATE INDEX rooms_branch_idx ON rooms(branch_id, name);
        ALTER TABLE kennels RENAME TO kennels_old;
        CREATE TABLE kennels (
            id INTEGER PRIMARY KEY,
            branch_id INTEGER NOT NULL DEFAULT 1 REFERENCES branches(id),
            name TEXT NOT NULL,
            capacity INTEGER NOT NULL CHECK (capacity > 0),
            max_weight_grams INTEGER CHECK (max_weight_grams IS NULL OR max_weight_grams > 0),
            isolation INTEGER NOT NULL DEFAULT 0 CHECK (isolation IN (0, 1)),
            created_at TEXT NOT NULL,
            UNIQUE (branch_id, name)
        );
        INSERT INTO kennels
            (id, branch_id, name, capacity, max_weight_grams, isolation, created_at)
            SELECT id, 1, name, capacity, max_weight_grams, isolation, created_at
            FROM kennels_old;
        DROP TABLE kennels_old;
        CREATE INDEX kennels_branch_idx ON kennels(branch_id, name);
        ALTER TABLE medicine_batches RENAME TO medicine_batches_old;
        CREATE TABLE medicine_batches (
            id INTEGER PRIMARY KEY,
            medicine_id INTEGER NOT NULL REFERENCES medicines(id),
            branch_id INTEGER NOT NULL DEFAULT 1 REFERENCES branches(id),
            lot TEXT NOT NULL,
            expires_on TEXT NOT NULL,
            quantity_on_hand INTEGER NOT NULL DEFAULT 0 CHECK (quantity_on_hand >= 0),
            created_at TEXT NOT NULL,
            UNIQUE (medicine_id, branch_id, lot)
        );
        INSERT INTO medicine_batches
            (id, medicine_id, branch_id, lot, expires_on, quantity_on_hand, created_at)
            SELECT id, medicine_id, 1, lot, expires_on, quantity_on_hand, created_at
            FROM medicine_batches_old;
        DROP TABLE medicine_batches_old;
        CREATE INDEX medicine_batches_expiry_idx
            ON medicine_batches(medicine_id, branch_id, expires_on);
        ALTER TABLE stock_movements RENAME TO stock_movements_old;
        CREATE TABLE stock_movements (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER NOT NULL REFERENCES medicine_batches(id),
            kind TEXT NOT NULL
                CHECK (kind IN ('receive', 'dispense', 'adjust', 'waste', 'return',
                                'transfer_out', 'transfer_in')),
            quantity_delta INTEGER NOT NULL CHECK (quantity_delta != 0),
            balance_after INTEGER NOT NULL CHECK (balance_after >= 0),
            reason TEXT NOT NULL,
            actor TEXT NOT NULL,
            witness TEXT,
            animal_id INTEGER REFERENCES animals(id),
            visit_id INTEGER REFERENCES visits(id),
            created_at TEXT NOT NULL
        );
        INSERT INTO stock_movements
            (id, batch_id, kind, quantity_delta, balance_after, reason, actor,
             witness, animal_id, visit_id, created_at)
            SELECT id, batch_id, kind, quantity_delta, balance_after, reason, actor,
                   witness, animal_id, visit_id, created_at
            FROM stock_movements_old;
        DROP TABLE stock_movements_old;
        CREATE INDEX stock_movements_batch_idx ON stock_movements(batch_id, id);
        ALTER TABLE stock_counts RENAME TO stock_counts_old;
        CREATE TABLE stock_counts (
            id INTEGER PRIMARY KEY,
            branch_id INTEGER NOT NULL DEFAULT 1 REFERENCES branches(id),
            counted_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'completed', 'cancelled')),
            created_by TEXT NOT NULL,
            completed_by TEXT,
            created_at TEXT NOT NULL,
            completed_at TEXT
        );
        INSERT INTO stock_counts
            (id, branch_id, counted_on, status, created_by, completed_by,
             created_at, completed_at)
            SELECT id, 1, counted_on, status, created_by, completed_by,
                   created_at, completed_at
            FROM stock_counts_old;
        DROP TABLE stock_counts_old;
        CREATE INDEX stock_counts_branch_idx ON stock_counts(branch_id, status);
        """,
    ),
    (
        16,
        """
        ALTER TABLE branches ADD COLUMN rota_enforced INTEGER NOT NULL DEFAULT 0
            CHECK (rota_enforced IN (0, 1));
        CREATE TABLE rota_weeks (
            id INTEGER PRIMARY KEY,
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            week_start TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'published')),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            published_by TEXT,
            published_at TEXT,
            UNIQUE (branch_id, week_start)
        );
        CREATE TABLE shifts (
            id INTEGER PRIMARY KEY,
            rota_week_id INTEGER NOT NULL REFERENCES rota_weeks(id),
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            staff_id INTEGER NOT NULL REFERENCES staff(id),
            role_on_shift TEXT NOT NULL
                CHECK (role_on_shift IN ('veterinarian', 'nurse', 'receptionist')),
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL CHECK (ends_at > starts_at),
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'published', 'cancelled', 'completed')),
            cancel_reason TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX shifts_staff_idx ON shifts(staff_id, starts_at);
        CREATE INDEX shifts_branch_idx ON shifts(branch_id, starts_at, status);
        CREATE TABLE shift_swaps (
            id INTEGER PRIMARY KEY,
            shift_id INTEGER NOT NULL REFERENCES shifts(id),
            counterpart_shift_id INTEGER NOT NULL REFERENCES shifts(id),
            requested_by_staff_id INTEGER NOT NULL REFERENCES staff(id),
            counterpart_staff_id INTEGER NOT NULL REFERENCES staff(id),
            status TEXT NOT NULL DEFAULT 'pending_counterpart'
                CHECK (status IN ('pending_counterpart', 'pending_manager',
                                  'approved', 'rejected', 'cancelled')),
            reason TEXT,
            decided_by TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK (shift_id != counterpart_shift_id),
            CHECK (requested_by_staff_id != counterpart_staff_id)
        );
        CREATE INDEX shift_swaps_shift_idx ON shift_swaps(shift_id, status);
        """,
    ),
)
