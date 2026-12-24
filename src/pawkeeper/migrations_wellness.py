"""Preventive-wellness schema migration (version 29).

A screening protocol is reference data: one species (or ``any``) at
one life stage (``puppy``, ``kitten``, ``adult``, ``senior`` or
``any``), repeated every ``interval_days``, with checklist items of
kind exam/blood/urine/faecal/dental/weight/vaccination_review/
parasite. An item is unique per protocol, kind and label, so the
same check cannot be listed twice on one checklist.

A wellness enrolment puts one animal on one protocol; one open
(active or paused) enrolment per animal and protocol, so the same
programme cannot run twice while a paused one waits to resume. A
wellness check is one veterinarian's visit against an enrolment,
with one result row per checklist item assessed; the check stamps
the next due date one interval after the visit. Parasite treatments
are one product given on one day for one kind of cover - the same
kind cannot be recorded twice on one day for one animal, so a
double dose cannot hide as two rows.
"""

from __future__ import annotations

WELLNESS_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        29,
        """
        CREATE TABLE screening_protocols (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            species TEXT NOT NULL,
            life_stage TEXT NOT NULL
                CHECK (life_stage IN ('puppy', 'kitten', 'adult',
                                      'senior', 'any')),
            interval_days INTEGER NOT NULL
                CHECK (interval_days BETWEEN 1 AND 3650),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX screening_protocols_match_idx
            ON screening_protocols(species, life_stage, active, id);
        CREATE TABLE protocol_items (
            id INTEGER PRIMARY KEY,
            protocol_id INTEGER NOT NULL
                REFERENCES screening_protocols(id),
            kind TEXT NOT NULL
                CHECK (kind IN ('exam', 'blood', 'urine', 'faecal',
                                'dental', 'weight',
                                'vaccination_review', 'parasite')),
            label TEXT NOT NULL,
            required INTEGER NOT NULL DEFAULT 1
                CHECK (required IN (0, 1)),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (protocol_id, kind, label)
        );
        CREATE INDEX protocol_items_protocol_idx
            ON protocol_items(protocol_id, id);
        CREATE TABLE wellness_enrolments (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            protocol_id INTEGER NOT NULL
                REFERENCES screening_protocols(id),
            enrolled_on TEXT NOT NULL,
            next_due_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'paused', 'completed',
                                  'cancelled')),
            enrolled_by INTEGER NOT NULL REFERENCES staff(id),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (next_due_on >= enrolled_on)
        );
        CREATE UNIQUE INDEX wellness_enrolments_open_idx
            ON wellness_enrolments(animal_id, protocol_id)
            WHERE status IN ('active', 'paused');
        CREATE INDEX wellness_enrolments_animal_idx
            ON wellness_enrolments(animal_id, status, id);
        CREATE INDEX wellness_enrolments_due_idx
            ON wellness_enrolments(status, next_due_on, id);
        CREATE TABLE wellness_checks (
            id INTEGER PRIMARY KEY,
            enrolment_id INTEGER NOT NULL
                REFERENCES wellness_enrolments(id),
            checked_on TEXT NOT NULL,
            checked_by INTEGER NOT NULL REFERENCES staff(id),
            overall_status TEXT NOT NULL
                CHECK (overall_status IN ('pass', 'follow_up',
                                          'refer')),
            notes TEXT,
            next_due_on TEXT NOT NULL,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (next_due_on > checked_on)
        );
        CREATE INDEX wellness_checks_enrolment_idx
            ON wellness_checks(enrolment_id, checked_on, id);
        CREATE TABLE wellness_check_items (
            id INTEGER PRIMARY KEY,
            check_id INTEGER NOT NULL REFERENCES wellness_checks(id),
            protocol_item_id INTEGER NOT NULL
                REFERENCES protocol_items(id),
            status TEXT NOT NULL
                CHECK (status IN ('done', 'skipped', 'abnormal')),
            finding TEXT,
            UNIQUE (check_id, protocol_item_id),
            CHECK (status != 'abnormal' OR finding IS NOT NULL)
        );
        CREATE INDEX wellness_check_items_check_idx
            ON wellness_check_items(check_id, id);
        CREATE TABLE parasite_treatments (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            product TEXT NOT NULL,
            kind TEXT NOT NULL
                CHECK (kind IN ('flea', 'tick', 'worm', 'heartworm',
                                'combined')),
            administered_on TEXT NOT NULL,
            next_due_on TEXT NOT NULL,
            administered_by INTEGER NOT NULL REFERENCES staff(id),
            batch TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (next_due_on > administered_on),
            UNIQUE (animal_id, kind, administered_on)
        );
        CREATE INDEX parasite_treatments_animal_idx
            ON parasite_treatments(animal_id, kind, administered_on, id);
        CREATE INDEX parasite_treatments_due_idx
            ON parasite_treatments(kind, next_due_on, id);
        """,
    ),
)
