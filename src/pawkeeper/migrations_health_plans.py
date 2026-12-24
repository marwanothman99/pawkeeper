"""Pet health plan schema (version 42).

A health plan is a subscription wellness product: a monthly price
in integer cents, a term in whole months, and the entitlements one
term year includes - counted vaccinations, health checks and
parasite treatments, plus a dental discount percent that applies
while the plan runs. A plan belongs to one branch or, with
``branch_id`` NULL, is sold network-wide; its code is unique across
the network either way, because the code is what staff quote.

An enrolment is one animal on one plan from ``started_on`` for the
plan's term: ``ends_on`` is derived at enrolment (the day before
the term anniversary) and stored so due lists stay set-based, and
the monthly price is snapshotted so a later plan cannot rewrite
what this client agreed to pay. At most one enrolment per animal
is open (``active`` or ``paused``) at a time - a partial unique
index - while cancelled and completed rows stay as history.
``completed`` is stored only when an enrolment is swept at
re-enrolment; presentation derives it from ``ends_on`` regardless,
so the two can never disagree about what a client is told.
Cancellation carries its reason and settlement note on the row,
mirrored by CHECKs, because the variance figures alone do not say
what was agreed.

Payments are the monthly schedule generated in full at enrolment,
one row per term month; ``paid_on`` NULL is an unpaid instalment
and its status (scheduled, due, overdue, paid) is derived at read
time, never stored. Entitlement usage is one consumed included
item with the list value it carried, so a cancellation settlement
can compare paid-to-date against value actually used.
"""

from __future__ import annotations

HEALTH_PLAN_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        42,
        """
        CREATE TABLE health_plans (
            id INTEGER PRIMARY KEY,
            branch_id INTEGER REFERENCES branches(id),
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            monthly_price_cents INTEGER NOT NULL
                CHECK (monthly_price_cents BETWEEN 1 AND 10000000),
            term_months INTEGER NOT NULL
                CHECK (term_months BETWEEN 1 AND 60),
            vaccinations_included INTEGER NOT NULL DEFAULT 0
                CHECK (vaccinations_included BETWEEN 0 AND 100),
            health_checks_included INTEGER NOT NULL DEFAULT 0
                CHECK (health_checks_included BETWEEN 0 AND 100),
            parasite_treatments_included INTEGER NOT NULL DEFAULT 0
                CHECK (parasite_treatments_included BETWEEN 0 AND 100),
            dental_discount_percent INTEGER NOT NULL DEFAULT 0
                CHECK (dental_discount_percent BETWEEN 0 AND 100),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (vaccinations_included + health_checks_included
                   + parasite_treatments_included
                   + dental_discount_percent > 0)
        );
        CREATE INDEX health_plan_branch_idx
            ON health_plans(branch_id, active, code, id);
        CREATE TABLE plan_enrolments (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            plan_id INTEGER NOT NULL REFERENCES health_plans(id),
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            started_on TEXT NOT NULL,
            ends_on TEXT NOT NULL,
            monthly_price_cents INTEGER NOT NULL
                CHECK (monthly_price_cents BETWEEN 1 AND 10000000),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'paused', 'cancelled',
                                  'completed')),
            payment_method_note TEXT,
            cancel_reason TEXT,
            settlement_note TEXT,
            cancelled_on TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (ends_on >= started_on),
            CHECK ((status = 'cancelled') = (cancel_reason IS NOT NULL)),
            CHECK ((status = 'cancelled') = (settlement_note IS NOT NULL)),
            CHECK ((status = 'cancelled') = (cancelled_on IS NOT NULL)),
            CHECK (cancelled_on IS NULL OR cancelled_on >= started_on)
        );
        CREATE UNIQUE INDEX plan_enrolment_open_idx
            ON plan_enrolments(animal_id)
            WHERE status IN ('active', 'paused');
        CREATE INDEX plan_enrolment_plan_idx
            ON plan_enrolments(plan_id, status, ends_on, id);
        CREATE INDEX plan_enrolment_branch_idx
            ON plan_enrolments(branch_id, status, ends_on, id);
        CREATE INDEX plan_enrolment_ends_idx
            ON plan_enrolments(status, ends_on, id);
        CREATE TABLE plan_payments (
            id INTEGER PRIMARY KEY,
            enrolment_id INTEGER NOT NULL REFERENCES plan_enrolments(id),
            sequence INTEGER NOT NULL CHECK (sequence BETWEEN 1 AND 60),
            due_on TEXT NOT NULL,
            amount_cents INTEGER NOT NULL
                CHECK (amount_cents BETWEEN 1 AND 10000000),
            paid_on TEXT,
            payment_method TEXT,
            reference TEXT,
            recorded_by TEXT,
            created_at TEXT NOT NULL,
            UNIQUE (enrolment_id, sequence),
            UNIQUE (enrolment_id, due_on),
            CHECK ((paid_on IS NULL) = (payment_method IS NULL)),
            CHECK ((paid_on IS NULL) = (recorded_by IS NULL)),
            CHECK (paid_on IS NOT NULL OR reference IS NULL)
        );
        CREATE INDEX plan_payment_due_idx
            ON plan_payments(paid_on, due_on, enrolment_id, id);
        CREATE TABLE plan_entitlement_usage (
            id INTEGER PRIMARY KEY,
            enrolment_id INTEGER NOT NULL REFERENCES plan_enrolments(id),
            entitlement_type TEXT NOT NULL
                CHECK (entitlement_type IN ('vaccination', 'health_check',
                                            'parasite_treatment')),
            used_on TEXT NOT NULL,
            linked_record_reference TEXT,
            value_cents INTEGER NOT NULL DEFAULT 0
                CHECK (value_cents BETWEEN 0 AND 10000000),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX plan_usage_enrolment_idx
            ON plan_entitlement_usage(enrolment_id, entitlement_type,
                                      used_on, id);
        """,
    ),
)
