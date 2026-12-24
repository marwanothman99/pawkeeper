"""Client communications schema migration (version 24).

Owner preferences are one row per owner, created only when the owner
states a preference; absent means the documented defaults in
``pawkeeper.communications``. Consent rows are append-only, latest per
owner and purpose current. Communications are the log itself:
outbound rows move queued -> sent -> delivered (or failed), inbound
rows land as received, and ``scheduled_after`` carries a quiet-hours
deferral so a queued row says when it may go.
"""

from __future__ import annotations

COMMUNICATIONS_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        24,
        """
        CREATE TABLE owner_preferences (
            owner_id INTEGER PRIMARY KEY REFERENCES owners(id),
            preferred_channel TEXT NOT NULL DEFAULT 'email'
                CHECK (preferred_channel IN
                       ('email', 'sms', 'phone', 'post', 'none')),
            language TEXT NOT NULL DEFAULT 'en',
            marketing_opt_in INTEGER NOT NULL DEFAULT 0
                CHECK (marketing_opt_in IN (0, 1)),
            appointment_reminders INTEGER NOT NULL DEFAULT 1
                CHECK (appointment_reminders IN (0, 1)),
            lab_notifications INTEGER NOT NULL DEFAULT 1
                CHECK (lab_notifications IN (0, 1)),
            quiet_hours_start TEXT,
            quiet_hours_end TEXT,
            updated_by TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK ((quiet_hours_start IS NULL) = (quiet_hours_end IS NULL)),
            CHECK (quiet_hours_start IS NULL
                   OR quiet_hours_start != quiet_hours_end)
        );
        CREATE TABLE communication_consents (
            id INTEGER PRIMARY KEY,
            owner_id INTEGER NOT NULL REFERENCES owners(id),
            purpose TEXT NOT NULL
                CHECK (purpose IN ('marketing', 'appointment', 'lab', 'billing')),
            status TEXT NOT NULL
                CHECK (status IN ('granted', 'declined', 'revoked')),
            method TEXT NOT NULL
                CHECK (method IN ('verbal', 'written', 'electronic')),
            recorded_by TEXT NOT NULL,
            recorded_at TEXT NOT NULL,
            notes TEXT
        );
        CREATE INDEX communication_consents_owner_idx
            ON communication_consents(owner_id, purpose, id);
        CREATE TABLE communications (
            id INTEGER PRIMARY KEY,
            owner_id INTEGER NOT NULL REFERENCES owners(id),
            animal_id INTEGER REFERENCES animals(id),
            channel TEXT NOT NULL
                CHECK (channel IN ('email', 'sms', 'phone', 'post')),
            direction TEXT NOT NULL CHECK (direction IN ('outbound', 'inbound')),
            purpose TEXT NOT NULL
                CHECK (purpose IN ('marketing', 'appointment', 'lab', 'billing')),
            subject TEXT,
            body TEXT NOT NULL,
            status TEXT NOT NULL
                CHECK (status IN ('queued', 'sent', 'delivered', 'failed', 'received')),
            related_entity TEXT,
            related_id INTEGER,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            scheduled_after TEXT,
            sent_at TEXT,
            delivered_at TEXT,
            failure_reason TEXT,
            CHECK ((related_entity IS NULL) = (related_id IS NULL)),
            CHECK (status != 'failed' OR failure_reason IS NOT NULL),
            CHECK (direction != 'inbound' OR status = 'received'),
            CHECK (direction != 'outbound' OR status != 'received')
        );
        CREATE INDEX communications_owner_idx
            ON communications(owner_id, purpose, status, id);
        CREATE INDEX communications_animal_idx
            ON communications(animal_id, id);
        CREATE INDEX communications_queued_idx
            ON communications(status, created_at, id);
        """,
    ),
)
