"""Dental-health schema migration (version 27).

A dental chart is one veterinarian's examination of one animal's
mouth on one day, optionally during a visit, carrying an overall
grade (0 healthy to 4 severe). Tooth findings hang off a chart, one
row per tooth: the unique (chart, tooth) pair means a tooth recorded
missing cannot also carry plaque, fracture or any other finding in
the same chart - the chart is the state of the mouth that day, not
an event log. Tooth codes are modified Triadan numbers stored as
text (``104`` is the upper-right canine); the domain validates the
quadrant and position, the schema only bounds the shape.

Dental treatments are the plan that follows: planned against an
animal (and usually the chart and tooth that prompted it), then
scheduled, done or cancelled. Procedures that need general
anaesthesia link the surgery case that provided it, so the record
shows under what anaesthetic the work was done. The status checks
keep the stamps consistent: a done treatment has a done date and a
performer, and no other status carries either.
"""

from __future__ import annotations

DENTAL_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        27,
        """
        CREATE TABLE dental_charts (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            visit_id INTEGER REFERENCES visits(id),
            examined_by INTEGER NOT NULL REFERENCES staff(id),
            examined_on TEXT NOT NULL,
            overall_grade INTEGER NOT NULL
                CHECK (overall_grade BETWEEN 0 AND 4),
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX dental_charts_animal_idx
            ON dental_charts(animal_id, examined_on, id);
        CREATE INDEX dental_charts_examiner_idx
            ON dental_charts(examined_by, examined_on, id);
        CREATE TABLE tooth_findings (
            id INTEGER PRIMARY KEY,
            chart_id INTEGER NOT NULL REFERENCES dental_charts(id),
            tooth_code TEXT NOT NULL
                CHECK (length(tooth_code) = 3
                       AND tooth_code GLOB '[1-4][0-9][0-9]'),
            finding TEXT NOT NULL
                CHECK (finding IN ('healthy', 'plaque', 'tartar',
                                   'gingivitis', 'periodontal', 'fracture',
                                   'missing', 'resorption', 'mobility')),
            severity INTEGER NOT NULL CHECK (severity BETWEEN 0 AND 3),
            note TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (chart_id, tooth_code),
            CHECK (finding NOT IN ('healthy', 'missing') OR severity = 0),
            CHECK (finding IN ('healthy', 'missing') OR severity >= 1)
        );
        CREATE INDEX tooth_findings_chart_idx
            ON tooth_findings(chart_id, tooth_code);
        CREATE TABLE dental_treatments (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            chart_id INTEGER REFERENCES dental_charts(id),
            tooth_code TEXT
                CHECK (tooth_code IS NULL
                       OR (length(tooth_code) = 3
                           AND tooth_code GLOB '[1-4][0-9][0-9]')),
            procedure TEXT NOT NULL
                CHECK (procedure IN ('scale', 'polish', 'extraction',
                                     'root_canal', 'crown', 'filling',
                                     'other')),
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'scheduled', 'done',
                                  'cancelled')),
            price_code TEXT REFERENCES price_items(code),
            planned_on TEXT NOT NULL,
            done_on TEXT,
            performed_by INTEGER REFERENCES staff(id),
            anaesthesia_case_id INTEGER REFERENCES surgery_cases(id),
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((status = 'done') = (done_on IS NOT NULL)),
            CHECK ((status = 'done') = (performed_by IS NOT NULL))
        );
        CREATE INDEX dental_treatments_animal_idx
            ON dental_treatments(animal_id, status, planned_on, id);
        CREATE INDEX dental_treatments_due_idx
            ON dental_treatments(status, planned_on, id);
        CREATE INDEX dental_treatments_chart_idx
            ON dental_treatments(chart_id, id);
        """,
    ),
)
