"""End-of-life schema migration (version 34).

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
)
