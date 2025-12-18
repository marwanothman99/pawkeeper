"""Emergency triage and critical-care monitoring schema (version 37).

A triage assessment scores one animal at one branch on the five
category scale (1 red/resuscitation to 5 blue/non-urgent) with the
vitals snapshot taken at the door. The disposition may be pending
(null) while the animal waits - that pending state is what the
reassessment-overdue list judges against each category's target
minutes - and once set it is stamped. An ``admit`` disposition may
link the hospitalisation admission it led to, and only that
disposition may; a ``dead_on_arrival`` disposition links the death
record of that manner, and only that disposition may, at category 1
with no vitals snapshot, because a dead animal has none to record.
Vitals bounds mirror ``validation.VITAL_RANGES`` and the temperature
tenths range, so the schema refuses what the domain refuses.

A monitoring chart watches one animal at one branch, optionally the
admission it belongs to, at a fixed observation interval; at most
one chart per admission is active at once (the partial unique
index), and the close stamps and reason exist exactly when the
chart is closed. Observations hang off the chart with the same
vitals bounds, blood pressure as a pair with systolic above
diastolic, and at least one clinical field - a note alone is not an
observation.
"""

from __future__ import annotations

TRIAGE_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        37,
        """
        CREATE TABLE triage_assessments (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            assessed_by INTEGER NOT NULL REFERENCES staff(id),
            assessed_at TEXT NOT NULL,
            presenting_complaint TEXT NOT NULL,
            category INTEGER NOT NULL CHECK (category BETWEEN 1 AND 5),
            heart_rate INTEGER
                CHECK (heart_rate IS NULL OR heart_rate BETWEEN 10 AND 300),
            respiratory_rate INTEGER
                CHECK (respiratory_rate IS NULL
                       OR respiratory_rate BETWEEN 2 AND 120),
            temperature_tenths INTEGER
                CHECK (temperature_tenths IS NULL
                       OR temperature_tenths BETWEEN 300 AND 450),
            mucous_membrane TEXT
                CHECK (mucous_membrane IS NULL OR mucous_membrane IN
                       ('pink', 'pale', 'cyanotic', 'icteric',
                        'injected', 'muddy')),
            crt_tenths INTEGER
                CHECK (crt_tenths IS NULL OR crt_tenths BETWEEN 1 AND 100),
            pain_score INTEGER
                CHECK (pain_score IS NULL OR pain_score BETWEEN 0 AND 10),
            mentation TEXT
                CHECK (mentation IS NULL OR mentation IN
                       ('bright', 'quiet', 'dull', 'stuporous', 'comatose')),
            disposition TEXT
                CHECK (disposition IS NULL OR disposition IN
                       ('admit', 'treat_and_discharge', 'refer',
                        'euthanasia_discussed', 'dead_on_arrival')),
            disposition_at TEXT,
            admission_id INTEGER REFERENCES admissions(id),
            death_record_id INTEGER UNIQUE REFERENCES death_records(id),
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((disposition IS NOT NULL) = (disposition_at IS NOT NULL)),
            CHECK (disposition_at IS NULL OR disposition_at >= assessed_at),
            CHECK (admission_id IS NULL OR disposition = 'admit'),
            CHECK ((disposition = 'dead_on_arrival')
                   = (death_record_id IS NOT NULL)),
            CHECK (disposition != 'dead_on_arrival' OR category = 1),
            CHECK (disposition != 'dead_on_arrival' OR (
                heart_rate IS NULL AND respiratory_rate IS NULL
                AND temperature_tenths IS NULL AND mucous_membrane IS NULL
                AND crt_tenths IS NULL AND pain_score IS NULL
                AND mentation IS NULL))
        );
        CREATE INDEX triage_animal_idx
            ON triage_assessments(animal_id, assessed_at, id);
        CREATE INDEX triage_pending_idx
            ON triage_assessments(disposition, category, assessed_at, id);
        CREATE INDEX triage_branch_idx
            ON triage_assessments(branch_id, assessed_at, id);
        CREATE TABLE monitoring_charts (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            admission_id INTEGER REFERENCES admissions(id),
            started_by INTEGER NOT NULL REFERENCES staff(id),
            started_at TEXT NOT NULL,
            interval_minutes INTEGER NOT NULL
                CHECK (interval_minutes BETWEEN 5 AND 1440),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'closed')),
            closed_by INTEGER REFERENCES staff(id),
            closed_at TEXT,
            close_reason TEXT,
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((status = 'closed') = (closed_at IS NOT NULL)),
            CHECK ((closed_at IS NOT NULL) = (close_reason IS NOT NULL)),
            CHECK ((closed_at IS NOT NULL) = (closed_by IS NOT NULL)),
            CHECK (closed_at IS NULL OR closed_at >= started_at)
        );
        CREATE UNIQUE INDEX monitoring_chart_active_admission_idx
            ON monitoring_charts(admission_id)
            WHERE status = 'active' AND admission_id IS NOT NULL;
        CREATE INDEX monitoring_chart_animal_idx
            ON monitoring_charts(animal_id, status, started_at, id);
        CREATE INDEX monitoring_chart_branch_idx
            ON monitoring_charts(branch_id, status, id);
        CREATE TABLE monitoring_observations (
            id INTEGER PRIMARY KEY,
            chart_id INTEGER NOT NULL REFERENCES monitoring_charts(id),
            observed_at TEXT NOT NULL,
            observer_id INTEGER NOT NULL REFERENCES staff(id),
            heart_rate INTEGER
                CHECK (heart_rate IS NULL OR heart_rate BETWEEN 10 AND 300),
            respiratory_rate INTEGER
                CHECK (respiratory_rate IS NULL
                       OR respiratory_rate BETWEEN 2 AND 120),
            temperature_tenths INTEGER
                CHECK (temperature_tenths IS NULL
                       OR temperature_tenths BETWEEN 300 AND 450),
            spo2_percent INTEGER
                CHECK (spo2_percent IS NULL OR spo2_percent BETWEEN 50 AND 100),
            systolic_bp INTEGER
                CHECK (systolic_bp IS NULL OR systolic_bp BETWEEN 40 AND 300),
            diastolic_bp INTEGER
                CHECK (diastolic_bp IS NULL OR diastolic_bp BETWEEN 20 AND 200),
            pain_score INTEGER
                CHECK (pain_score IS NULL OR pain_score BETWEEN 0 AND 10),
            mentation TEXT
                CHECK (mentation IS NULL OR mentation IN
                       ('bright', 'quiet', 'dull', 'stuporous', 'comatose')),
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((systolic_bp IS NULL) = (diastolic_bp IS NULL)),
            CHECK (systolic_bp IS NULL OR systolic_bp > diastolic_bp),
            CHECK (heart_rate IS NOT NULL OR respiratory_rate IS NOT NULL
                   OR temperature_tenths IS NOT NULL
                   OR spo2_percent IS NOT NULL OR systolic_bp IS NOT NULL
                   OR pain_score IS NOT NULL OR mentation IS NOT NULL)
        );
        CREATE INDEX monitoring_observation_chart_idx
            ON monitoring_observations(chart_id, observed_at, id);
        """,
    ),
)
