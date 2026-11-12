"""Inpatient fluid-therapy plans and treatment sheets (version 45).

A fluid plan is the prescription behind the older fluid orders:
one admission (the animal derived from it), prescribed by a
veterinarian, at a weight-based rate stored in tenths of a
ml/kg/hr beside the patient-weight snapshot in tenths of a kg it
was judged against, the dehydration percentage the deficit derives
from, and the maintenance and ongoing-losses allowances per day.
Administrations are the charted volumes actually given against a
plan, with the losses recorded at the same check, so expected
volume, variance and fluid balance all derive from recorded rows
rather than being stored figures that can drift.

A treatment task is one line of the inpatient treatment sheet:
what is due, when, for which role, optionally recurring at an
interval (the series is generated as individual rows in one
transaction, so each occurrence is completed, missed or skipped
on its own). The CHECKs mirror the coherence the domain enforces,
so raw writes cannot forge a half-closed plan or task.
"""

from __future__ import annotations

FLUID_THERAPY_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        45,
        """
        CREATE TABLE fluid_plans (
            id INTEGER PRIMARY KEY,
            admission_id INTEGER NOT NULL REFERENCES admissions(id),
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            prescribed_by INTEGER NOT NULL REFERENCES staff(id),
            fluid_type TEXT NOT NULL
                CHECK (fluid_type IN ('lactated_ringers',
                    'normal_saline', 'dextrose_saline', 'dextrose_5',
                    'plasma', 'whole_blood', 'other')),
            rate_ml_per_kg_hr_tenths INTEGER NOT NULL
                CHECK (rate_ml_per_kg_hr_tenths BETWEEN 1 AND 1000),
            weight_kg_tenths INTEGER NOT NULL
                CHECK (weight_kg_tenths BETWEEN 1 AND 20000),
            dehydration_percent INTEGER NOT NULL DEFAULT 0
                CHECK (dehydration_percent BETWEEN 0 AND 15),
            maintenance_ml_per_day INTEGER NOT NULL DEFAULT 0
                CHECK (maintenance_ml_per_day BETWEEN 0 AND 20000),
            ongoing_losses_ml_per_day INTEGER NOT NULL DEFAULT 0
                CHECK (ongoing_losses_ml_per_day BETWEEN 0 AND 20000),
            started_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'completed', 'stopped')),
            stopped_by INTEGER REFERENCES staff(id),
            stopped_at TEXT,
            stop_reason TEXT
                CHECK (stop_reason IS NULL
                       OR length(stop_reason) BETWEEN 1 AND 500),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((status = 'active')
                   = (stopped_at IS NULL AND stopped_by IS NULL
                      AND stop_reason IS NULL)),
            CHECK (status <> 'stopped' OR stop_reason IS NOT NULL),
            CHECK (status <> 'completed' OR stop_reason IS NULL),
            CHECK (stopped_at IS NULL OR stopped_at >= started_at)
        );
        CREATE TABLE fluid_administrations (
            id INTEGER PRIMARY KEY,
            plan_id INTEGER NOT NULL REFERENCES fluid_plans(id),
            recorded_by INTEGER NOT NULL REFERENCES staff(id),
            recorded_at TEXT NOT NULL,
            volume_ml INTEGER NOT NULL
                CHECK (volume_ml BETWEEN 1 AND 10000),
            losses_ml INTEGER NOT NULL DEFAULT 0
                CHECK (losses_ml BETWEEN 0 AND 10000),
            route TEXT NOT NULL CHECK (route IN ('iv', 'sc', 'io')),
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE treatment_tasks (
            id INTEGER PRIMARY KEY,
            admission_id INTEGER NOT NULL REFERENCES admissions(id),
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            task_type TEXT NOT NULL
                CHECK (task_type IN ('medication', 'feeding', 'walk',
                    'wound_care', 'physio', 'other')),
            description TEXT NOT NULL
                CHECK (length(description) BETWEEN 1 AND 500),
            scheduled_at TEXT NOT NULL,
            interval_hours INTEGER
                CHECK (interval_hours IS NULL
                       OR interval_hours BETWEEN 1 AND 168),
            assigned_role TEXT NOT NULL
                CHECK (assigned_role IN ('veterinarian', 'nurse',
                    'receptionist')),
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'done', 'missed',
                    'skipped')),
            done_by INTEGER REFERENCES staff(id),
            done_at TEXT,
            skip_reason TEXT
                CHECK (skip_reason IS NULL
                       OR length(skip_reason) BETWEEN 1 AND 500),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((status = 'done')
                   = (done_by IS NOT NULL AND done_at IS NOT NULL)),
            CHECK (status <> 'skipped' OR skip_reason IS NOT NULL),
            CHECK (status = 'skipped' OR skip_reason IS NULL),
            CHECK (done_at IS NULL OR done_at >= scheduled_at)
        );
        CREATE INDEX fluid_plan_admission_idx
            ON fluid_plans(admission_id, status, started_at, id);
        CREATE INDEX fluid_plan_status_idx
            ON fluid_plans(status, started_at, id);
        CREATE INDEX fluid_administration_plan_idx
            ON fluid_administrations(plan_id, recorded_at, id);
        CREATE INDEX treatment_task_admission_idx
            ON treatment_tasks(admission_id, status, scheduled_at, id);
        CREATE INDEX treatment_task_due_idx
            ON treatment_tasks(status, scheduled_at, assigned_role, id);
        """,
    ),
)
