"""Home visit schema migration (version 33).

A home visit sends one named staff member to one animal at the
client's address, dispatched from one branch. The client is the
animal's owner, derived at booking and stored beside the visit so the
record still names who was visited if the animal later changes hands;
the address is a snapshot for the same reason - the owner moving
house must not rewrite where a past visit happened. The scheduled
window is the arrival window the client was promised, 15 minutes to
12 hours, half-open for overlap purposes like every other window.
Travel distance, travel time and the visit fee are optional planning
figures the completion step may replace with actuals. The outcome is
its own row, written in the same transaction that completes the
visit: findings always, and a follow-up date exactly when follow-up
is required, so the overdue list judges a date that cannot be
missing.
"""

from __future__ import annotations

HOME_VISITS_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        33,
        """
        CREATE TABLE home_visits (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            owner_id INTEGER NOT NULL REFERENCES owners(id),
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            staff_id INTEGER NOT NULL REFERENCES staff(id),
            reason TEXT NOT NULL,
            visit_address TEXT NOT NULL,
            address_notes TEXT,
            scheduled_start TEXT NOT NULL,
            scheduled_end TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'scheduled'
                CHECK (status IN ('scheduled', 'en_route', 'in_progress',
                                  'completed', 'cancelled', 'no_show')),
            travel_distance_metres INTEGER
                CHECK (travel_distance_metres IS NULL
                       OR travel_distance_metres BETWEEN 0 AND 500000),
            travel_minutes INTEGER
                CHECK (travel_minutes IS NULL
                       OR travel_minutes BETWEEN 0 AND 720),
            visit_fee_cents INTEGER
                CHECK (visit_fee_cents IS NULL
                       OR visit_fee_cents BETWEEN 0 AND 10000000),
            notes TEXT,
            departed_at TEXT,
            arrived_at TEXT,
            completed_at TEXT,
            status_reason TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (CAST(strftime('%s', scheduled_end) AS INTEGER)
                   - CAST(strftime('%s', scheduled_start) AS INTEGER)
                   BETWEEN 900 AND 43200),
            CHECK (departed_at IS NULL OR arrived_at IS NULL
                   OR arrived_at >= departed_at),
            CHECK (arrived_at IS NULL OR completed_at IS NULL
                   OR completed_at >= arrived_at),
            CHECK (completed_at IS NULL
                   OR completed_at >= scheduled_start),
            CHECK ((status IN ('cancelled', 'no_show'))
                   = (status_reason IS NOT NULL)),
            CHECK ((status = 'completed') = (completed_at IS NOT NULL))
        );
        CREATE INDEX home_visits_staff_window_idx
            ON home_visits(staff_id, status, scheduled_start, scheduled_end);
        CREATE INDEX home_visits_animal_idx
            ON home_visits(animal_id, scheduled_start, id);
        CREATE INDEX home_visits_branch_idx
            ON home_visits(branch_id, status, scheduled_start, id);
        CREATE INDEX home_visits_upcoming_idx
            ON home_visits(status, scheduled_start, id);
        CREATE TABLE home_visit_outcomes (
            id INTEGER PRIMARY KEY,
            home_visit_id INTEGER NOT NULL UNIQUE REFERENCES home_visits(id),
            findings TEXT NOT NULL,
            follow_up_required INTEGER NOT NULL DEFAULT 0
                CHECK (follow_up_required IN (0, 1)),
            follow_up_by TEXT,
            recorded_by INTEGER NOT NULL REFERENCES staff(id),
            recorded_at TEXT NOT NULL,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((follow_up_required = 1) = (follow_up_by IS NOT NULL))
        );
        CREATE INDEX home_visit_outcomes_follow_up_idx
            ON home_visit_outcomes(follow_up_required, follow_up_by, home_visit_id);
        """,
    ),
)
