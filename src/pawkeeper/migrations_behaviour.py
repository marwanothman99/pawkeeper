"""Behaviour and training schema migration (version 32).

A behaviour assessment scores one animal on five dimensions - fear,
aggression, anxiety, sociability and handling, each 0 (none or fully
at ease) to 5 (severe) - in one context, because the same animal is
not the same animal at home, in the clinic and in boarding. A
training plan is one goal pursued by one method under one trainer;
it is active, paused, completed or cancelled, and its review date is
what the overdue list judges. A training session is one dated
sitting of a plan, scored 0-10 for how the animal did. A behaviour
incident is one event - a bite, a scratch, a lunge, an escape,
resource guarding or another kind - graded 1-5 for severity; a
severe incident (4 or 5) always needs follow-up, stays open until
resolved, and while open it blocks boarding and service bookings.
"""

from __future__ import annotations

BEHAVIOUR_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        32,
        """
        CREATE TABLE behaviour_assessments (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            assessed_by INTEGER NOT NULL REFERENCES staff(id),
            assessed_on TEXT NOT NULL,
            context TEXT NOT NULL
                CHECK (context IN ('clinic', 'home', 'boarding')),
            fear_score INTEGER NOT NULL CHECK (fear_score BETWEEN 0 AND 5),
            aggression_score INTEGER NOT NULL
                CHECK (aggression_score BETWEEN 0 AND 5),
            anxiety_score INTEGER NOT NULL
                CHECK (anxiety_score BETWEEN 0 AND 5),
            sociability_score INTEGER NOT NULL
                CHECK (sociability_score BETWEEN 0 AND 5),
            handling_score INTEGER NOT NULL
                CHECK (handling_score BETWEEN 0 AND 5),
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX behaviour_assessments_animal_idx
            ON behaviour_assessments(animal_id, assessed_on, id);
        CREATE TABLE training_plans (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            trainer_id INTEGER NOT NULL REFERENCES staff(id),
            goal TEXT NOT NULL,
            method TEXT NOT NULL
                CHECK (method IN ('positive_reinforcement',
                                  'desensitisation',
                                  'counter_conditioning', 'other')),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'paused', 'completed',
                                  'cancelled')),
            starts_on TEXT NOT NULL,
            review_on TEXT NOT NULL,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (review_on >= starts_on)
        );
        CREATE INDEX training_plans_animal_idx
            ON training_plans(animal_id, status, id);
        CREATE INDEX training_plans_review_idx
            ON training_plans(status, review_on, id);
        CREATE TABLE training_sessions (
            id INTEGER PRIMARY KEY,
            plan_id INTEGER NOT NULL REFERENCES training_plans(id),
            session_on TEXT NOT NULL,
            duration_minutes INTEGER NOT NULL
                CHECK (duration_minutes BETWEEN 5 AND 240),
            location TEXT,
            exercises TEXT NOT NULL,
            score INTEGER NOT NULL CHECK (score BETWEEN 0 AND 10),
            trainer_id INTEGER NOT NULL REFERENCES staff(id),
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX training_sessions_plan_idx
            ON training_sessions(plan_id, session_on, id);
        CREATE TABLE behaviour_incidents (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            occurred_at TEXT NOT NULL,
            kind TEXT NOT NULL
                CHECK (kind IN ('bite', 'scratch', 'lunge', 'escape',
                                'resource_guarding', 'other')),
            severity INTEGER NOT NULL CHECK (severity BETWEEN 1 AND 5),
            context TEXT,
            reported_by INTEGER NOT NULL REFERENCES staff(id),
            follow_up_required INTEGER NOT NULL DEFAULT 0
                CHECK (follow_up_required IN (0, 1)),
            resolved_at TEXT,
            resolved_by INTEGER REFERENCES staff(id),
            resolution TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (severity < 4 OR follow_up_required = 1),
            CHECK ((resolved_at IS NULL) = (resolved_by IS NULL)),
            CHECK (resolved_at IS NULL OR resolved_at >= occurred_at)
        );
        CREATE INDEX behaviour_incidents_animal_idx
            ON behaviour_incidents(animal_id, occurred_at, id);
        CREATE INDEX behaviour_incidents_open_idx
            ON behaviour_incidents(resolved_at, severity, animal_id);
        """,
    ),
)
