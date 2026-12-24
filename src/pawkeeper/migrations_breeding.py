"""Reproduction and breeding schema migration (version 31).

A heat cycle is one intact female's recorded season, from
``started_on`` to an optional ``ended_on`` (open while she is still
in season); cycles for one animal never overlap, judged in the
domain because an open cycle has no stored end. A mating pairs one
female with either a registered male or a named external sire -
exactly one, so parentage is never ambiguous - by natural service,
artificial insemination, or frozen or thawed semen. A pregnancy
check is one veterinarian's examination, optionally against the
mating it follows; only a pregnant result carries an estimated due
date and a foetus count. A litter is one birth event whose alive
and stillborn counts sum to the total born, and a neonate is one
recorded offspring of a litter, optionally linked to the animal
record created for it - one animal, one neonate row.
"""

from __future__ import annotations

BREEDING_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        31,
        """
        CREATE TABLE heat_cycles (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            started_on TEXT NOT NULL,
            ended_on TEXT,
            signs TEXT,
            recorded_by INTEGER NOT NULL REFERENCES staff(id),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (ended_on IS NULL OR ended_on >= started_on)
        );
        CREATE INDEX heat_cycles_animal_idx
            ON heat_cycles(animal_id, started_on, id);
        CREATE TABLE matings (
            id INTEGER PRIMARY KEY,
            female_id INTEGER NOT NULL REFERENCES animals(id),
            male_id INTEGER REFERENCES animals(id),
            external_sire TEXT,
            method TEXT NOT NULL
                CHECK (method IN ('natural', 'ai', 'frozen', 'thawed')),
            mated_on TEXT NOT NULL,
            performed_by INTEGER NOT NULL REFERENCES staff(id),
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((male_id IS NULL) != (external_sire IS NULL)),
            CHECK (male_id IS NULL OR male_id != female_id),
            CHECK (method != 'natural' OR male_id IS NOT NULL)
        );
        CREATE INDEX matings_female_idx
            ON matings(female_id, mated_on, id);
        CREATE INDEX matings_male_idx
            ON matings(male_id, mated_on, id);
        CREATE TABLE pregnancy_checks (
            id INTEGER PRIMARY KEY,
            mating_id INTEGER REFERENCES matings(id),
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            checked_on TEXT NOT NULL,
            method TEXT NOT NULL
                CHECK (method IN ('ultrasound', 'palpation', 'xray',
                                  'hormone')),
            result TEXT NOT NULL
                CHECK (result IN ('pregnant', 'not_pregnant',
                                  'uncertain')),
            estimated_due_on TEXT,
            foetus_count INTEGER
                CHECK (foetus_count IS NULL
                       OR foetus_count BETWEEN 1 AND 30),
            checked_by INTEGER NOT NULL REFERENCES staff(id),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (result = 'pregnant' OR estimated_due_on IS NULL),
            CHECK (result = 'pregnant' OR foetus_count IS NULL),
            CHECK (estimated_due_on IS NULL
                   OR estimated_due_on > checked_on)
        );
        CREATE INDEX pregnancy_checks_animal_idx
            ON pregnancy_checks(animal_id, checked_on, id);
        CREATE INDEX pregnancy_checks_due_idx
            ON pregnancy_checks(result, estimated_due_on, id);
        CREATE INDEX pregnancy_checks_mating_idx
            ON pregnancy_checks(mating_id, checked_on, id);
        CREATE TABLE litters (
            id INTEGER PRIMARY KEY,
            mother_id INTEGER NOT NULL REFERENCES animals(id),
            mating_id INTEGER REFERENCES matings(id),
            born_on TEXT NOT NULL,
            total_born INTEGER NOT NULL
                CHECK (total_born BETWEEN 1 AND 30),
            born_alive INTEGER NOT NULL CHECK (born_alive >= 0),
            stillborn INTEGER NOT NULL CHECK (stillborn >= 0),
            complications TEXT,
            attended_by INTEGER NOT NULL REFERENCES staff(id),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (born_alive + stillborn = total_born)
        );
        CREATE INDEX litters_mother_idx
            ON litters(mother_id, born_on, id);
        CREATE INDEX litters_mating_idx
            ON litters(mating_id, born_on, id);
        CREATE TABLE neonates (
            id INTEGER PRIMARY KEY,
            litter_id INTEGER NOT NULL REFERENCES litters(id),
            animal_id INTEGER REFERENCES animals(id),
            sex TEXT NOT NULL
                CHECK (sex IN ('female', 'male', 'unknown')),
            birth_weight_grams INTEGER
                CHECK (birth_weight_grams IS NULL
                       OR birth_weight_grams BETWEEN 1 AND 10000),
            status TEXT NOT NULL
                CHECK (status IN ('alive', 'stillborn', 'deceased',
                                  'sold', 'retained')),
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE UNIQUE INDEX neonates_animal_idx
            ON neonates(animal_id) WHERE animal_id IS NOT NULL;
        CREATE INDEX neonates_litter_idx
            ON neonates(litter_id, status, id);
        """,
    ),
)
