"""Service and nutrition schema migrations (version 20 onwards).

Migration 20 adds service areas (the grooming salon and daycare
rooms of a branch, each with a concurrent capacity), prepaid session
packages, the purchases animals hold against them, and the bookings
that occupy an area for a window. A booking may draw on a purchase;
the session is consumed when the booking completes, never earlier,
so ``sessions_used`` only ever counts work that really happened.

Migration 21 adds nutrition plans (one active per animal, enforced
by a partial unique index), the append-only weight entries behind
them, and the plan reviews that adjust the calorie allowance.

Migration 22 adds telemedicine consultations, their append-only
consent records (the latest row per consult and type is the current
position) and the notes/advice timeline kept during a consult.

Migration 23 adds referrals between branches or to an external
specialist, the document checklist attached to a referral, and its
notes timeline. Exactly one destination is enforced in SQL as well
as in the domain: a destination branch XOR an external specialist.
"""

from __future__ import annotations

SERVICES_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        20,
        """
        CREATE TABLE service_areas (
            id INTEGER PRIMARY KEY,
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            name TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('grooming', 'daycare')),
            capacity INTEGER NOT NULL CHECK (capacity > 0),
            max_weight_grams INTEGER
                CHECK (max_weight_grams IS NULL OR max_weight_grams > 0),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_at TEXT NOT NULL,
            UNIQUE (branch_id, name)
        );
        CREATE INDEX service_areas_branch_idx
            ON service_areas(branch_id, kind, name);
        CREATE TABLE service_packages (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('grooming', 'daycare')),
            sessions_total INTEGER NOT NULL CHECK (sessions_total > 0),
            price_code TEXT REFERENCES price_items(code),
            validity_days INTEGER NOT NULL CHECK (validity_days > 0),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_at TEXT NOT NULL
        );
        CREATE TABLE package_purchases (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            package_id INTEGER NOT NULL REFERENCES service_packages(id),
            purchased_on TEXT NOT NULL,
            expires_on TEXT NOT NULL CHECK (expires_on >= purchased_on),
            sessions_used INTEGER NOT NULL DEFAULT 0
                CHECK (sessions_used >= 0),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'exhausted', 'expired', 'cancelled')),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX package_purchases_animal_idx
            ON package_purchases(animal_id, status, expires_on);
        CREATE INDEX package_purchases_package_idx
            ON package_purchases(package_id, status);
        CREATE TABLE service_bookings (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            area_id INTEGER NOT NULL REFERENCES service_areas(id),
            package_purchase_id INTEGER REFERENCES package_purchases(id),
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL CHECK (ends_at > starts_at),
            status TEXT NOT NULL DEFAULT 'booked'
                CHECK (status IN ('booked', 'checked_in', 'completed',
                                  'cancelled', 'no_show')),
            notes TEXT,
            created_by TEXT NOT NULL,
            checked_in_at TEXT,
            completed_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX service_bookings_area_idx
            ON service_bookings(area_id, starts_at, ends_at);
        CREATE INDEX service_bookings_animal_idx
            ON service_bookings(animal_id, starts_at, ends_at);
        CREATE INDEX service_bookings_purchase_idx
            ON service_bookings(package_purchase_id, status);
        """,
    ),
    (
        21,
        """
        CREATE TABLE nutrition_plans (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            veterinarian_id INTEGER NOT NULL REFERENCES staff(id),
            goal TEXT NOT NULL CHECK (goal IN ('lose', 'gain', 'maintain')),
            start_weight_grams INTEGER NOT NULL
                CHECK (start_weight_grams BETWEEN 10 AND 2000000),
            target_weight_grams INTEGER NOT NULL
                CHECK (target_weight_grams BETWEEN 10 AND 2000000),
            daily_kcal INTEGER NOT NULL CHECK (daily_kcal BETWEEN 1 AND 50000),
            food_name TEXT NOT NULL,
            grams_per_day INTEGER NOT NULL CHECK (grams_per_day BETWEEN 1 AND 50000),
            starts_on TEXT NOT NULL,
            review_on TEXT NOT NULL CHECK (review_on >= starts_on),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'achieved', 'paused', 'cancelled')),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            closed_by TEXT,
            closed_at TEXT,
            closed_reason TEXT
        );
        CREATE UNIQUE INDEX nutrition_plans_one_active_idx
            ON nutrition_plans(animal_id) WHERE status = 'active';
        CREATE INDEX nutrition_plans_review_idx
            ON nutrition_plans(status, review_on, id);
        CREATE INDEX nutrition_plans_animal_idx
            ON nutrition_plans(animal_id, status, starts_on);
        CREATE TABLE weight_entries (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            plan_id INTEGER REFERENCES nutrition_plans(id),
            recorded_on TEXT NOT NULL,
            weight_grams INTEGER NOT NULL
                CHECK (weight_grams BETWEEN 10 AND 2000000),
            body_condition_score INTEGER
                CHECK (body_condition_score IS NULL
                       OR body_condition_score BETWEEN 1 AND 9),
            recorded_by TEXT NOT NULL,
            source TEXT NOT NULL CHECK (source IN ('visit', 'manual', 'service')),
            visit_id INTEGER REFERENCES visits(id),
            created_at TEXT NOT NULL
        );
        CREATE INDEX weight_entries_animal_idx
            ON weight_entries(animal_id, recorded_on, id);
        CREATE INDEX weight_entries_plan_idx
            ON weight_entries(plan_id, recorded_on, id);
        CREATE TABLE plan_reviews (
            id INTEGER PRIMARY KEY,
            plan_id INTEGER NOT NULL REFERENCES nutrition_plans(id),
            reviewed_on TEXT NOT NULL,
            reviewer_id INTEGER NOT NULL REFERENCES staff(id),
            decision TEXT NOT NULL
                CHECK (decision IN ('continue', 'adjust', 'achieve', 'pause')),
            new_daily_kcal INTEGER
                CHECK (new_daily_kcal IS NULL OR new_daily_kcal BETWEEN 1 AND 50000),
            next_review_on TEXT,
            notes TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX plan_reviews_plan_idx
            ON plan_reviews(plan_id, reviewed_on, id);
        """,
    ),
    (
        22,
        """
        CREATE TABLE tele_consults (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            veterinarian_id INTEGER NOT NULL REFERENCES staff(id),
            branch_id INTEGER REFERENCES branches(id),
            channel TEXT NOT NULL CHECK (channel IN ('video', 'phone', 'chat')),
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL CHECK (ends_at > starts_at),
            status TEXT NOT NULL DEFAULT 'scheduled'
                CHECK (status IN ('scheduled', 'consent_pending', 'ready',
                                  'in_progress', 'completed', 'cancelled',
                                  'no_show', 'failed')),
            reason TEXT NOT NULL,
            meeting_ref TEXT,
            recording_requested INTEGER NOT NULL DEFAULT 0
                CHECK (recording_requested IN (0, 1)),
            consent_revoked INTEGER NOT NULL DEFAULT 0
                CHECK (consent_revoked IN (0, 1)),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            started_at TEXT,
            ended_at TEXT,
            outcome TEXT CHECK (status != 'completed' OR outcome IS NOT NULL),
            follow_up_required INTEGER NOT NULL DEFAULT 0
                CHECK (follow_up_required IN (0, 1)),
            status_reason TEXT
        );
        CREATE INDEX tele_consults_vet_idx
            ON tele_consults(veterinarian_id, starts_at, ends_at);
        CREATE INDEX tele_consults_animal_idx
            ON tele_consults(animal_id, starts_at, ends_at);
        CREATE INDEX tele_consults_status_idx
            ON tele_consults(status, starts_at, id);
        CREATE TABLE tele_consents (
            id INTEGER PRIMARY KEY,
            consult_id INTEGER NOT NULL REFERENCES tele_consults(id),
            owner_id INTEGER NOT NULL REFERENCES owners(id),
            consent_type TEXT NOT NULL
                CHECK (consent_type IN ('recording', 'data_sharing', 'treatment')),
            status TEXT NOT NULL
                CHECK (status IN ('granted', 'declined', 'revoked')),
            recorded_by TEXT NOT NULL,
            recorded_at TEXT NOT NULL,
            method TEXT NOT NULL
                CHECK (method IN ('verbal', 'written', 'electronic')),
            notes TEXT
        );
        CREATE INDEX tele_consents_consult_idx
            ON tele_consents(consult_id, consent_type, id);
        CREATE TABLE tele_notes (
            id INTEGER PRIMARY KEY,
            consult_id INTEGER NOT NULL REFERENCES tele_consults(id),
            author TEXT NOT NULL,
            kind TEXT NOT NULL
                CHECK (kind IN ('note', 'advice', 'prescription_ref')),
            body TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX tele_notes_consult_idx
            ON tele_notes(consult_id, id);
        """,
    ),
    (
        23,
        """
        CREATE TABLE referrals (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            from_branch_id INTEGER NOT NULL REFERENCES branches(id),
            to_branch_id INTEGER REFERENCES branches(id),
            external_specialist TEXT,
            referring_vet_id INTEGER NOT NULL REFERENCES staff(id),
            receiving_vet_id INTEGER REFERENCES staff(id),
            specialty TEXT NOT NULL,
            urgency TEXT NOT NULL
                CHECK (urgency IN ('routine', 'urgent', 'emergency')),
            reason TEXT NOT NULL,
            clinical_summary TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'sent', 'accepted', 'declined',
                                  'scheduled', 'completed', 'cancelled',
                                  'expired')),
            sent_at TEXT,
            sent_by TEXT,
            responded_at TEXT,
            responded_by TEXT,
            appointment_id INTEGER UNIQUE REFERENCES appointments(id),
            outcome TEXT
                CHECK (status != 'completed' OR outcome IS NOT NULL),
            decline_reason TEXT
                CHECK (status != 'declined' OR decline_reason IS NOT NULL),
            cancel_reason TEXT
                CHECK (status != 'cancelled' OR cancel_reason IS NOT NULL),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            expires_on TEXT NOT NULL,
            CHECK ((to_branch_id IS NULL) != (external_specialist IS NULL)),
            CHECK (to_branch_id IS NULL OR to_branch_id != from_branch_id),
            CHECK (external_specialist IS NULL OR receiving_vet_id IS NULL)
        );
        CREATE INDEX referrals_animal_idx
            ON referrals(animal_id, status, id);
        CREATE INDEX referrals_destination_idx
            ON referrals(to_branch_id, status, urgency, expires_on);
        CREATE INDEX referrals_origin_idx
            ON referrals(from_branch_id, status, id);
        CREATE INDEX referrals_awaiting_idx
            ON referrals(status, urgency, sent_at, expires_on);
        CREATE TABLE referral_documents (
            id INTEGER PRIMARY KEY,
            referral_id INTEGER NOT NULL REFERENCES referrals(id),
            kind TEXT NOT NULL
                CHECK (kind IN ('history', 'lab', 'imaging', 'consent',
                                'other')),
            reference TEXT NOT NULL,
            recorded_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (referral_id, kind, reference)
        );
        CREATE INDEX referral_documents_referral_idx
            ON referral_documents(referral_id, id);
        CREATE TABLE referral_notes (
            id INTEGER PRIMARY KEY,
            referral_id INTEGER NOT NULL REFERENCES referrals(id),
            author TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX referral_notes_referral_idx
            ON referral_notes(referral_id, id);
        """,
    ),
)
