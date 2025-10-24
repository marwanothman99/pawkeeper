"""End-of-life schema migrations (versions 34-35).

Animals carry no status column, so the euthanasia record is the
death record: one per animal (unique), naming the client consent
that preceded it - reference, who recorded it and when, never after
the act - the attending veterinarian, an optional staff witness and
whether the owner was present. The owner is snapshotted from the
animal, like a home visit's client, so a later ownership change
cannot rewrite whose consent it was. Body-care arrangements hang off
that record, one per death: the type decides which lifecycle stamps
may exist (ashes only return from an individual cremation, a
cremated stamp only on a cremation), and the status/stamp
correspondence is checked here as well as in the domain. Condolence
communications are append-only rows against the death, so a card and
a call both stay on record and the due list is deaths with none.

Version 35 generalises the death itself: ``death_records`` is the one
record per animal that marks it deceased, whatever the manner -
euthanasia (linked to its consent record), natural, inpatient
(linked to the admission), dead on arrival or unknown - backfilled
from the euthanasia records version 34 created. The manner/link
correspondence is checked here as well as in the domain: a euthanasia
manner exists exactly when a euthanasia record is linked, an
inpatient manner exactly when an admission is. Body-care
arrangements and condolences are rebuilt to hang off the death
record, so aftercare works for every manner, not only euthanasia.
"""

from __future__ import annotations

END_OF_LIFE_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        34,
        """
        CREATE TABLE euthanasia_records (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL UNIQUE REFERENCES animals(id),
            owner_id INTEGER NOT NULL REFERENCES owners(id),
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            attending_staff_id INTEGER NOT NULL REFERENCES staff(id),
            consent_reference TEXT NOT NULL,
            consent_recorded_by INTEGER NOT NULL REFERENCES staff(id),
            consent_at TEXT NOT NULL,
            performed_at TEXT NOT NULL,
            reason_category TEXT NOT NULL
                CHECK (reason_category IN ('terminal_illness', 'chronic_pain',
                                           'behavioural', 'age_related',
                                           'trauma', 'quality_of_life',
                                           'other')),
            reason_notes TEXT,
            method_notes TEXT,
            witness_staff_id INTEGER REFERENCES staff(id),
            owner_present INTEGER NOT NULL DEFAULT 0
                CHECK (owner_present IN (0, 1)),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (consent_at <= performed_at),
            CHECK (witness_staff_id IS NULL
                   OR witness_staff_id <> attending_staff_id)
        );
        CREATE INDEX euthanasia_branch_idx
            ON euthanasia_records(branch_id, performed_at, id);
        CREATE INDEX euthanasia_owner_idx
            ON euthanasia_records(owner_id, performed_at, id);
        CREATE TABLE body_care_arrangements (
            id INTEGER PRIMARY KEY,
            euthanasia_record_id INTEGER NOT NULL UNIQUE
                REFERENCES euthanasia_records(id),
            arrangement_type TEXT NOT NULL
                CHECK (arrangement_type IN ('individual_cremation',
                                            'communal_cremation', 'burial',
                                            'client_collection', 'donation')),
            provider_name TEXT,
            status TEXT NOT NULL DEFAULT 'arranged'
                CHECK (status IN ('arranged', 'collected_by_provider',
                                  'cremated', 'ashes_returned', 'completed')),
            arranged_at TEXT NOT NULL,
            collected_at TEXT,
            cremated_at TEXT,
            ashes_returned_at TEXT,
            ashes_return_method TEXT
                CHECK (ashes_return_method IS NULL
                       OR ashes_return_method IN ('collected_by_client',
                                                  'posted', 'hand_delivered')),
            ashes_returned_to TEXT,
            completed_at TEXT,
            paw_print_requested INTEGER NOT NULL DEFAULT 0
                CHECK (paw_print_requested IN (0, 1)),
            keepsake_requested INTEGER NOT NULL DEFAULT 0
                CHECK (keepsake_requested IN (0, 1)),
            keepsake_description TEXT,
            fee_cents INTEGER
                CHECK (fee_cents IS NULL
                       OR fee_cents BETWEEN 0 AND 10000000),
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (collected_at IS NULL OR collected_at >= arranged_at),
            CHECK (cremated_at IS NULL
                   OR (arrangement_type IN ('individual_cremation',
                                            'communal_cremation')
                       AND collected_at IS NOT NULL
                       AND cremated_at >= collected_at)),
            CHECK (ashes_returned_at IS NULL
                   OR (arrangement_type = 'individual_cremation'
                       AND cremated_at IS NOT NULL
                       AND ashes_returned_at >= cremated_at)),
            CHECK (completed_at IS NULL OR completed_at >= arranged_at),
            CHECK ((status IN ('collected_by_provider', 'cremated',
                               'ashes_returned'))
                   <= (collected_at IS NOT NULL)),
            CHECK ((status IN ('cremated', 'ashes_returned')
                    OR (status = 'completed'
                        AND arrangement_type = 'communal_cremation'))
                   = (cremated_at IS NOT NULL)),
            CHECK ((status = 'ashes_returned')
                   = (ashes_returned_at IS NOT NULL)),
            CHECK ((status = 'completed') = (completed_at IS NOT NULL)),
            CHECK (ashes_return_method IS NULL
                   OR status = 'ashes_returned'),
            CHECK (ashes_returned_to IS NULL OR status = 'ashes_returned')
        );
        CREATE INDEX body_care_status_idx
            ON body_care_arrangements(status, arranged_at, id);
        CREATE INDEX body_care_provider_idx
            ON body_care_arrangements(provider_name, status, id);
        CREATE TABLE condolence_communications (
            id INTEGER PRIMARY KEY,
            euthanasia_record_id INTEGER NOT NULL
                REFERENCES euthanasia_records(id),
            owner_id INTEGER NOT NULL REFERENCES owners(id),
            channel TEXT NOT NULL
                CHECK (channel IN ('email', 'sms', 'phone', 'post')),
            template_ref TEXT,
            sent_at TEXT NOT NULL,
            sent_by INTEGER NOT NULL REFERENCES staff(id),
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX condolence_record_idx
            ON condolence_communications(euthanasia_record_id, sent_at, id);
        CREATE INDEX condolence_owner_idx
            ON condolence_communications(owner_id, sent_at, id);
        """,
    ),
    (
        35,
        """
        CREATE TABLE death_records (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL UNIQUE REFERENCES animals(id),
            owner_id INTEGER NOT NULL REFERENCES owners(id),
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            manner TEXT NOT NULL
                CHECK (manner IN ('euthanasia', 'natural', 'inpatient',
                                  'dead_on_arrival', 'unknown')),
            died_at TEXT NOT NULL,
            recorded_by INTEGER NOT NULL REFERENCES staff(id),
            cause TEXT,
            notes TEXT,
            euthanasia_record_id INTEGER UNIQUE
                REFERENCES euthanasia_records(id),
            admission_id INTEGER UNIQUE REFERENCES admissions(id),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((manner = 'euthanasia')
                   = (euthanasia_record_id IS NOT NULL)),
            CHECK ((manner = 'inpatient') = (admission_id IS NOT NULL))
        );
        CREATE INDEX death_branch_idx
            ON death_records(branch_id, manner, died_at, id);
        CREATE INDEX death_owner_idx
            ON death_records(owner_id, died_at, id);
        INSERT INTO death_records (animal_id, owner_id, branch_id, manner,
            died_at, recorded_by, cause, notes, euthanasia_record_id,
            admission_id, created_by, created_at)
            SELECT animal_id, owner_id, branch_id, 'euthanasia',
                   performed_at, attending_staff_id, reason_category,
                   reason_notes, id, NULL, created_by, created_at
            FROM euthanasia_records ORDER BY id;
        ALTER TABLE body_care_arrangements RENAME TO body_care_old;
        CREATE TABLE body_care_arrangements (
            id INTEGER PRIMARY KEY,
            death_record_id INTEGER NOT NULL UNIQUE
                REFERENCES death_records(id),
            arrangement_type TEXT NOT NULL
                CHECK (arrangement_type IN ('individual_cremation',
                                            'communal_cremation', 'burial',
                                            'client_collection', 'donation')),
            provider_name TEXT,
            status TEXT NOT NULL DEFAULT 'arranged'
                CHECK (status IN ('arranged', 'collected_by_provider',
                                  'cremated', 'ashes_returned', 'completed')),
            arranged_at TEXT NOT NULL,
            collected_at TEXT,
            cremated_at TEXT,
            ashes_returned_at TEXT,
            ashes_return_method TEXT
                CHECK (ashes_return_method IS NULL
                       OR ashes_return_method IN ('collected_by_client',
                                                  'posted', 'hand_delivered')),
            ashes_returned_to TEXT,
            completed_at TEXT,
            paw_print_requested INTEGER NOT NULL DEFAULT 0
                CHECK (paw_print_requested IN (0, 1)),
            keepsake_requested INTEGER NOT NULL DEFAULT 0
                CHECK (keepsake_requested IN (0, 1)),
            keepsake_description TEXT,
            fee_cents INTEGER
                CHECK (fee_cents IS NULL
                       OR fee_cents BETWEEN 0 AND 10000000),
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (collected_at IS NULL OR collected_at >= arranged_at),
            CHECK (cremated_at IS NULL
                   OR (arrangement_type IN ('individual_cremation',
                                            'communal_cremation')
                       AND collected_at IS NOT NULL
                       AND cremated_at >= collected_at)),
            CHECK (ashes_returned_at IS NULL
                   OR (arrangement_type = 'individual_cremation'
                       AND cremated_at IS NOT NULL
                       AND ashes_returned_at >= cremated_at)),
            CHECK (completed_at IS NULL OR completed_at >= arranged_at),
            CHECK ((status IN ('collected_by_provider', 'cremated',
                               'ashes_returned'))
                   <= (collected_at IS NOT NULL)),
            CHECK ((status IN ('cremated', 'ashes_returned')
                    OR (status = 'completed'
                        AND arrangement_type = 'communal_cremation'))
                   = (cremated_at IS NOT NULL)),
            CHECK ((status = 'ashes_returned')
                   = (ashes_returned_at IS NOT NULL)),
            CHECK ((status = 'completed') = (completed_at IS NOT NULL)),
            CHECK (ashes_return_method IS NULL
                   OR status = 'ashes_returned'),
            CHECK (ashes_returned_to IS NULL OR status = 'ashes_returned')
        );
        INSERT INTO body_care_arrangements (id, death_record_id,
            arrangement_type, provider_name, status, arranged_at,
            collected_at, cremated_at, ashes_returned_at,
            ashes_return_method, ashes_returned_to, completed_at,
            paw_print_requested, keepsake_requested, keepsake_description,
            fee_cents, notes, created_by, created_at)
            SELECT c.id, d.id, c.arrangement_type, c.provider_name,
                   c.status, c.arranged_at, c.collected_at, c.cremated_at,
                   c.ashes_returned_at, c.ashes_return_method,
                   c.ashes_returned_to, c.completed_at,
                   c.paw_print_requested, c.keepsake_requested,
                   c.keepsake_description, c.fee_cents, c.notes,
                   c.created_by, c.created_at
            FROM body_care_old c
            JOIN death_records d
              ON d.euthanasia_record_id = c.euthanasia_record_id;
        DROP TABLE body_care_old;
        CREATE INDEX body_care_status_idx
            ON body_care_arrangements(status, arranged_at, id);
        CREATE INDEX body_care_provider_idx
            ON body_care_arrangements(provider_name, status, id);
        ALTER TABLE condolence_communications RENAME TO condolence_old;
        CREATE TABLE condolence_communications (
            id INTEGER PRIMARY KEY,
            death_record_id INTEGER NOT NULL
                REFERENCES death_records(id),
            owner_id INTEGER NOT NULL REFERENCES owners(id),
            channel TEXT NOT NULL
                CHECK (channel IN ('email', 'sms', 'phone', 'post')),
            template_ref TEXT,
            sent_at TEXT NOT NULL,
            sent_by INTEGER NOT NULL REFERENCES staff(id),
            notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        INSERT INTO condolence_communications (id, death_record_id,
            owner_id, channel, template_ref, sent_at, sent_by, notes,
            created_by, created_at)
            SELECT c.id, d.id, c.owner_id, c.channel, c.template_ref,
                   c.sent_at, c.sent_by, c.notes, c.created_by, c.created_at
            FROM condolence_old c
            JOIN death_records d
              ON d.euthanasia_record_id = c.euthanasia_record_id;
        DROP TABLE condolence_old;
        CREATE INDEX condolence_record_idx
            ON condolence_communications(death_record_id, sent_at, id);
        CREATE INDEX condolence_owner_idx
            ON condolence_communications(owner_id, sent_at, id);
        """,
    ),
)
