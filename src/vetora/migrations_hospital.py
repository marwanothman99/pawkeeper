"""Inpatient hospitalisation schema migration (version 30).

A ward cage is one branch's inpatient place: ``standard``,
``isolation`` (exactly one animal, for contagious cases), ``oxygen``
or ``ic`` (intensive care), holding up to ``capacity`` animals under
an optional weight limit, names unique per branch like kennels. An
admission puts one animal in one cage under one attending
veterinarian from ``admitted_at`` until ``discharged_at`` - the
half-open interval capacity and one-open-admission rules judge - in
status ``admitted``, ``stable`` or ``critical`` while open, then
``discharged``, ``transferred`` or ``deceased`` finally. Observation
charts are the ward round's vitals timeline (temperature as exact
tenths, pain 0-10); fluid orders run one fluid type at one rate over
an interval, closed by stopping or completing them; a discharge
summary is the one written record a discharge requires.
"""

from __future__ import annotations

HOSPITAL_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        30,
        """
        CREATE TABLE ward_cages (
            id INTEGER PRIMARY KEY,
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            name TEXT NOT NULL,
            kind TEXT NOT NULL
                CHECK (kind IN ('standard', 'isolation', 'oxygen', 'ic')),
            capacity INTEGER NOT NULL CHECK (capacity BETWEEN 1 AND 20),
            max_weight_grams INTEGER
                CHECK (max_weight_grams IS NULL OR max_weight_grams > 0),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (branch_id, name),
            CHECK (kind != 'isolation' OR capacity = 1)
        );
        CREATE INDEX ward_cages_branch_idx
            ON ward_cages(branch_id, kind, active, id);
        CREATE TABLE admissions (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            cage_id INTEGER NOT NULL REFERENCES ward_cages(id),
            attending_vet_id INTEGER NOT NULL REFERENCES staff(id),
            admitted_at TEXT NOT NULL,
            discharged_at TEXT,
            status TEXT NOT NULL DEFAULT 'admitted'
                CHECK (status IN ('admitted', 'stable', 'critical',
                                  'discharged', 'transferred', 'deceased')),
            reason TEXT NOT NULL,
            diagnosis TEXT,
            contagious INTEGER NOT NULL DEFAULT 0
                CHECK (contagious IN (0, 1)),
            estimated_discharge_on TEXT,
            outcome_reason TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (discharged_at IS NULL OR discharged_at >= admitted_at),
            CHECK (status IN ('admitted', 'stable', 'critical')
                   OR discharged_at IS NOT NULL)
        );
        CREATE UNIQUE INDEX admissions_open_animal_idx
            ON admissions(animal_id)
            WHERE status IN ('admitted', 'stable', 'critical');
        CREATE INDEX admissions_cage_idx
            ON admissions(cage_id, status, admitted_at, id);
        CREATE INDEX admissions_animal_idx
            ON admissions(animal_id, admitted_at, id);
        CREATE INDEX admissions_overdue_idx
            ON admissions(status, estimated_discharge_on, id);
        CREATE TABLE observation_charts (
            id INTEGER PRIMARY KEY,
            admission_id INTEGER NOT NULL REFERENCES admissions(id),
            recorded_at TEXT NOT NULL,
            recorded_by INTEGER NOT NULL REFERENCES staff(id),
            temperature_tenths INTEGER
                CHECK (temperature_tenths IS NULL
                       OR temperature_tenths BETWEEN 300 AND 450),
            heart_rate INTEGER
                CHECK (heart_rate IS NULL OR heart_rate BETWEEN 10 AND 300),
            respiratory_rate INTEGER
                CHECK (respiratory_rate IS NULL
                       OR respiratory_rate BETWEEN 2 AND 120),
            pain_score INTEGER
                CHECK (pain_score IS NULL OR pain_score BETWEEN 0 AND 10),
            appetite TEXT
                CHECK (appetite IS NULL
                       OR appetite IN ('normal', 'reduced', 'absent')),
            mentation TEXT
                CHECK (mentation IS NULL OR mentation IN
                       ('bright', 'quiet', 'dull', 'stuporous', 'comatose')),
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX observation_charts_admission_idx
            ON observation_charts(admission_id, recorded_at, id);
        CREATE TABLE fluid_orders (
            id INTEGER PRIMARY KEY,
            admission_id INTEGER NOT NULL REFERENCES admissions(id),
            fluid_type TEXT NOT NULL
                CHECK (fluid_type IN ('lactated_ringers', 'normal_saline',
                                      'dextrose_saline', 'dextrose_5',
                                      'plasma', 'whole_blood', 'other')),
            rate_ml_per_hour INTEGER NOT NULL
                CHECK (rate_ml_per_hour BETWEEN 1 AND 2000),
            starts_at TEXT NOT NULL,
            ends_at TEXT,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'stopped', 'completed')),
            ordered_by INTEGER NOT NULL REFERENCES staff(id),
            stopped_by INTEGER REFERENCES staff(id),
            stopped_at TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (ends_at IS NULL OR ends_at > starts_at),
            CHECK (stopped_at IS NULL OR stopped_at >= starts_at),
            CHECK (status = 'active' OR stopped_at IS NOT NULL)
        );
        CREATE INDEX fluid_orders_admission_idx
            ON fluid_orders(admission_id, status, fluid_type, starts_at, id);
        CREATE TABLE discharge_summaries (
            id INTEGER PRIMARY KEY,
            admission_id INTEGER NOT NULL UNIQUE REFERENCES admissions(id),
            summary TEXT NOT NULL,
            medications TEXT,
            follow_up_on TEXT,
            discharged_by INTEGER NOT NULL REFERENCES staff(id),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """,
    ),
)
