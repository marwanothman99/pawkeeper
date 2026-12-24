"""Chronic-disease schema migration (version 28).

A chronic condition is a long-lived diagnosis on one animal -
diabetes, chronic kidney disease, hyperthyroidism, epilepsy,
arthritis or a free-labelled other - with the veterinarian who
diagnosed it, an optional stage, a review cadence and, when the
clinic manages to a number, a target range for one monitoring
metric. Values are integer milli-units (value x 1000) throughout:
glucose 5.500 mmol/L is 5500, weight 8.200 kg is 8200, so target
comparisons are exact integer arithmetic, never floats. The target
is all-or-none - metric, unit and both bounds together, low below
high - because a range without its unit is meaningless.

Monitoring readings hang off a condition, medication schedules
prescribe against it, adherence logs record each due day once
(unique per schedule and day) and flare episodes record
exacerbations. One open (active or remission) condition per animal,
code and label: the same diagnosis cannot be registered twice while
it is being managed, though a resolved one can recur as a new row.
"""

from __future__ import annotations

CHRONIC_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        28,
        """
        CREATE TABLE chronic_conditions (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            condition_code TEXT NOT NULL
                CHECK (condition_code IN ('diabetes', 'ckd',
                    'hyperthyroid', 'epilepsy', 'arthritis', 'other')),
            label TEXT,
            diagnosed_on TEXT NOT NULL,
            diagnosed_by INTEGER NOT NULL REFERENCES staff(id),
            stage TEXT,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'remission', 'resolved')),
            status_reason TEXT,
            status_on TEXT,
            target_metric TEXT
                CHECK (target_metric IS NULL OR target_metric IN
                    ('glucose', 'fructosamine', 'creatinine', 'sdma',
                     't4', 'weight', 'seizure_count', 'pain_score',
                     'other')),
            target_unit TEXT,
            target_low_milli INTEGER CHECK (target_low_milli >= 0),
            target_high_milli INTEGER CHECK (target_high_milli >= 0),
            review_interval_days INTEGER NOT NULL
                CHECK (review_interval_days BETWEEN 1 AND 3650),
            next_review_on TEXT NOT NULL,
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((target_metric IS NULL) = (target_unit IS NULL)),
            CHECK ((target_metric IS NULL) = (target_low_milli IS NULL)),
            CHECK ((target_metric IS NULL) = (target_high_milli IS NULL)),
            CHECK (target_low_milli IS NULL
                   OR target_low_milli < target_high_milli),
            CHECK (status != 'resolved'
                   OR (status_reason IS NOT NULL
                       AND status_on IS NOT NULL))
        );
        CREATE UNIQUE INDEX chronic_conditions_open_idx
            ON chronic_conditions(animal_id, condition_code,
                                  COALESCE(label, ''))
            WHERE status IN ('active', 'remission');
        CREATE INDEX chronic_conditions_animal_idx
            ON chronic_conditions(animal_id, status, id);
        CREATE INDEX chronic_conditions_review_idx
            ON chronic_conditions(status, next_review_on, id);
        CREATE TABLE monitoring_readings (
            id INTEGER PRIMARY KEY,
            condition_id INTEGER NOT NULL
                REFERENCES chronic_conditions(id),
            metric TEXT NOT NULL
                CHECK (metric IN ('glucose', 'fructosamine',
                    'creatinine', 'sdma', 't4', 'weight',
                    'seizure_count', 'pain_score', 'other')),
            value_milli INTEGER NOT NULL CHECK (value_milli >= 0),
            unit TEXT NOT NULL,
            recorded_at TEXT NOT NULL,
            source TEXT NOT NULL
                CHECK (source IN ('clinic', 'home', 'lab')),
            recorded_by TEXT NOT NULL,
            lab_order_id INTEGER REFERENCES lab_orders(id),
            created_at TEXT NOT NULL
        );
        CREATE INDEX monitoring_readings_condition_idx
            ON monitoring_readings(condition_id, metric, recorded_at, id);
        CREATE TABLE medication_schedules (
            id INTEGER PRIMARY KEY,
            condition_id INTEGER NOT NULL
                REFERENCES chronic_conditions(id),
            medicine_id INTEGER REFERENCES medicines(id),
            drug_name TEXT NOT NULL,
            dose_text TEXT NOT NULL,
            frequency_per_day INTEGER NOT NULL
                CHECK (frequency_per_day BETWEEN 1 AND 6),
            starts_on TEXT NOT NULL,
            ends_on TEXT,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'paused', 'stopped')),
            prescribed_by INTEGER NOT NULL REFERENCES staff(id),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (ends_on IS NULL OR ends_on >= starts_on)
        );
        CREATE INDEX medication_schedules_condition_idx
            ON medication_schedules(condition_id, status, id);
        CREATE TABLE adherence_logs (
            id INTEGER PRIMARY KEY,
            schedule_id INTEGER NOT NULL
                REFERENCES medication_schedules(id),
            due_on TEXT NOT NULL,
            taken INTEGER NOT NULL CHECK (taken IN (0, 1)),
            recorded_by TEXT NOT NULL,
            recorded_at TEXT NOT NULL,
            note TEXT,
            UNIQUE (schedule_id, due_on)
        );
        CREATE INDEX adherence_logs_schedule_idx
            ON adherence_logs(schedule_id, due_on, id);
        CREATE TABLE flare_episodes (
            id INTEGER PRIMARY KEY,
            condition_id INTEGER NOT NULL
                REFERENCES chronic_conditions(id),
            started_on TEXT NOT NULL,
            ended_on TEXT,
            severity TEXT NOT NULL
                CHECK (severity IN ('mild', 'moderate', 'severe')),
            signs TEXT NOT NULL,
            treatment_notes TEXT,
            recorded_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (ended_on IS NULL OR ended_on >= started_on)
        );
        CREATE INDEX flare_episodes_condition_idx
            ON flare_episodes(condition_id, started_on, id);
        """,
    ),
)
