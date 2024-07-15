"""Grooming and daycare schema migrations (version 20 onwards).

Migration 20 adds service areas (the grooming salon and daycare
rooms of a branch, each with a concurrent capacity), prepaid session
packages, the purchases animals hold against them, and the bookings
that occupy an area for a window. A booking may draw on a purchase;
the session is consumed when the booking completes, never earlier,
so ``sessions_used`` only ever counts work that really happened.
"""

from __future__ import annotations

SERVICES_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        20,
        """
        CREATE TABLE service_areas (
            id INTEGER PRIMARY KEY,
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            name TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('grooming', 'daycare')),
            capacity INTEGER NOT NULL CHECK (capacity > 0),
            max_weight_grams INTEGER
                CHECK (max_weight_grams IS NULL OR max_weight_grams > 0),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_at TEXT NOT NULL,
            UNIQUE (branch_id, name)
        );
        CREATE INDEX service_areas_branch_idx
            ON service_areas(branch_id, kind, name);
        CREATE TABLE service_packages (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('grooming', 'daycare')),
            sessions_total INTEGER NOT NULL CHECK (sessions_total > 0),
            price_code TEXT REFERENCES price_items(code),
            validity_days INTEGER NOT NULL CHECK (validity_days > 0),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_at TEXT NOT NULL
        );
        CREATE TABLE package_purchases (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            package_id INTEGER NOT NULL REFERENCES service_packages(id),
            purchased_on TEXT NOT NULL,
            expires_on TEXT NOT NULL CHECK (expires_on >= purchased_on),
            sessions_used INTEGER NOT NULL DEFAULT 0
                CHECK (sessions_used >= 0),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'exhausted', 'expired', 'cancelled')),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX package_purchases_animal_idx
            ON package_purchases(animal_id, status, expires_on);
        CREATE INDEX package_purchases_package_idx
            ON package_purchases(package_id, status);
        CREATE TABLE service_bookings (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            area_id INTEGER NOT NULL REFERENCES service_areas(id),
            package_purchase_id INTEGER REFERENCES package_purchases(id),
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL CHECK (ends_at > starts_at),
            status TEXT NOT NULL DEFAULT 'booked'
                CHECK (status IN ('booked', 'checked_in', 'completed',
                                  'cancelled', 'no_show')),
            notes TEXT,
            created_by TEXT NOT NULL,
            checked_in_at TEXT,
            completed_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX service_bookings_area_idx
            ON service_bookings(area_id, starts_at, ends_at);
        CREATE INDEX service_bookings_animal_idx
            ON service_bookings(animal_id, starts_at, ends_at);
        CREATE INDEX service_bookings_purchase_idx
            ON service_bookings(package_purchase_id, status);
        """,
    ),
)
