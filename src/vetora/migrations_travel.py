"""Travel and export health certification schema (version 44).

A destination rule is operator-managed reference data: what one
destination country demands before an animal may travel there -
whether a rabies vaccination is required and how many days must
pass after it, whether a tapeworm treatment must fall inside a
window of hours before travel, and how many hours before travel
the clinical examination may be. The table is seeded empty on
purpose: entry rules change by country and season, so the practice
records the rules it works to rather than this build inventing
them.

A travel certificate is one animal's journey to one destination:
draft while the evidence is gathered (microchip snapshot, the
rabies vaccination relied on with its dates snapshotted, the
examination and tapeworm stamps), issued by a named veterinarian
under a unique certificate number once every destination rule is
met, then used for the journey or cancelled with a reason.
Expiry is derived, never stored: an issued certificate whose
travel date has passed unused is expired. An issued certificate
is immutable - the CHECKs below mirror the stamp coherence the
domain enforces, so raw writes cannot forge a half-issued row.
"""

from __future__ import annotations

TRAVEL_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        44,
        """
        CREATE TABLE certificate_requirements (
            id INTEGER PRIMARY KEY,
            country TEXT NOT NULL UNIQUE
                CHECK (length(country) BETWEEN 2 AND 60),
            rabies_required INTEGER NOT NULL DEFAULT 1
                CHECK (rabies_required IN (0, 1)),
            rabies_min_days INTEGER NOT NULL DEFAULT 21
                CHECK (rabies_min_days BETWEEN 0 AND 365),
            tapeworm_required INTEGER NOT NULL DEFAULT 0
                CHECK (tapeworm_required IN (0, 1)),
            tapeworm_window_hours INTEGER
                CHECK (tapeworm_window_hours IS NULL
                       OR tapeworm_window_hours BETWEEN 1 AND 720),
            exam_window_hours INTEGER NOT NULL DEFAULT 240
                CHECK (exam_window_hours BETWEEN 1 AND 2160),
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_by TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK (rabies_required = 1 OR rabies_min_days = 0),
            CHECK ((tapeworm_required = 1)
                   = (tapeworm_window_hours IS NOT NULL))
        );
        CREATE TABLE travel_certificates (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            owner_id INTEGER NOT NULL REFERENCES owners(id),
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            destination_country TEXT NOT NULL
                CHECK (length(destination_country) BETWEEN 2 AND 60),
            travel_on TEXT NOT NULL CHECK (length(travel_on) = 10),
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'issued', 'used',
                                  'cancelled')),
            certificate_number TEXT UNIQUE
                CHECK (certificate_number IS NULL
                       OR length(certificate_number) BETWEEN 1 AND 64),
            microchip_number TEXT
                CHECK (microchip_number IS NULL
                       OR length(microchip_number) BETWEEN 1 AND 32),
            rabies_vaccination_id INTEGER REFERENCES vaccinations(id),
            rabies_administered_on TEXT
                CHECK (rabies_administered_on IS NULL
                       OR length(rabies_administered_on) = 10),
            rabies_due_on TEXT
                CHECK (rabies_due_on IS NULL
                       OR length(rabies_due_on) = 10),
            clinical_exam_at TEXT,
            clinical_exam_by INTEGER REFERENCES staff(id),
            tapeworm_treated_at TEXT,
            tapeworm_treated_by INTEGER REFERENCES staff(id),
            issuing_vet_id INTEGER REFERENCES staff(id),
            issued_at TEXT,
            used_at TEXT,
            cancelled_at TEXT,
            cancel_reason TEXT,
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((rabies_vaccination_id IS NULL)
                   = (rabies_administered_on IS NULL)),
            CHECK ((rabies_vaccination_id IS NULL)
                   = (rabies_due_on IS NULL)),
            CHECK (rabies_due_on IS NULL
                   OR rabies_due_on > rabies_administered_on),
            CHECK ((clinical_exam_at IS NULL)
                   = (clinical_exam_by IS NULL)),
            CHECK ((tapeworm_treated_at IS NULL)
                   = (tapeworm_treated_by IS NULL)),
            CHECK (status <> 'draft' OR (certificate_number IS NULL
                   AND issuing_vet_id IS NULL AND issued_at IS NULL
                   AND used_at IS NULL AND cancelled_at IS NULL
                   AND cancel_reason IS NULL)),
            CHECK (status NOT IN ('issued', 'used')
                   OR (certificate_number IS NOT NULL
                       AND issuing_vet_id IS NOT NULL
                       AND issued_at IS NOT NULL
                       AND microchip_number IS NOT NULL
                       AND cancelled_at IS NULL
                       AND cancel_reason IS NULL)),
            CHECK ((status = 'used') = (used_at IS NOT NULL)
                   OR status = 'cancelled'),
            CHECK (status <> 'cancelled'
                   OR (cancelled_at IS NOT NULL
                       AND cancel_reason IS NOT NULL)),
            CHECK (used_at IS NULL OR used_at >= issued_at),
            CHECK (cancelled_at IS NULL OR issued_at IS NULL
                   OR cancelled_at >= issued_at)
        );
        CREATE INDEX travel_certificate_animal_idx
            ON travel_certificates(animal_id, travel_on, id);
        CREATE INDEX travel_certificate_branch_idx
            ON travel_certificates(branch_id, status, travel_on, id);
        CREATE INDEX travel_certificate_destination_idx
            ON travel_certificates(destination_country, status,
                                   travel_on, id);
        CREATE INDEX travel_certificate_status_idx
            ON travel_certificates(status, travel_on, id);
        """,
    ),
)
