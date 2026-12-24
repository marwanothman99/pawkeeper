"""Client credit control and debt management (version 46).

A credit account is one client's (owner's) agreed limit and payment
terms; debt itself is never stored - it derives from issued invoice
balances in ``invoice_totals`` - so the account carries only the
limit, the terms the ageing buckets judge against, and the
active/on-hold/closed gate with its hold reason. Debt chases are
the recorded pursuit of that derived debt, stage by stage. A
payment plan snapshots the debt at agreement time and spreads it
over instalments whose amounts sum to the snapshot exactly; the
plan's stored status is active/completed/cancelled, with
``defaulted`` derived at read time from an instalment more than
fourteen days overdue, so it can never go stale. The CHECKs mirror
the coherence the domain enforces, so raw writes cannot forge a
hold without a reason, a referral override on another stage, or an
instalment paid beyond its amount.
"""

from __future__ import annotations

CREDIT_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        46,
        """
        CREATE TABLE credit_accounts (
            id INTEGER PRIMARY KEY,
            owner_id INTEGER NOT NULL UNIQUE REFERENCES owners(id),
            credit_limit_cents INTEGER NOT NULL
                CHECK (credit_limit_cents BETWEEN 0 AND 100000000),
            terms_days INTEGER NOT NULL DEFAULT 30
                CHECK (terms_days BETWEEN 0 AND 365),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'on_hold', 'closed')),
            hold_reason TEXT CHECK (hold_reason IS NULL
                       OR length(hold_reason) BETWEEN 1 AND 500),
            status_changed_at TEXT NOT NULL,
            created_by TEXT NOT NULL, created_at TEXT NOT NULL,
            CHECK ((status = 'on_hold') = (hold_reason IS NOT NULL))
        );
        CREATE TABLE debt_chases (
            id INTEGER PRIMARY KEY,
            owner_id INTEGER NOT NULL REFERENCES owners(id),
            chased_at TEXT NOT NULL,
            channel TEXT NOT NULL CHECK (channel IN ('email', 'phone',
                    'letter', 'sms', 'in_person')),
            stage TEXT NOT NULL CHECK (stage IN ('reminder',
                    'first_notice', 'final_notice', 'referral')),
            outcome TEXT NOT NULL CHECK (length(outcome) BETWEEN 1 AND 500),
            next_action_on TEXT,
            override_reason TEXT CHECK (override_reason IS NULL
                       OR length(override_reason) BETWEEN 1 AND 500),
            created_by TEXT NOT NULL, created_at TEXT NOT NULL,
            CHECK (override_reason IS NULL OR stage = 'referral'),
            CHECK (next_action_on IS NULL
                   OR next_action_on >= substr(chased_at, 1, 10))
        );
        CREATE TABLE payment_plans (
            id INTEGER PRIMARY KEY,
            owner_id INTEGER NOT NULL REFERENCES owners(id),
            total_cents INTEGER NOT NULL
                CHECK (total_cents BETWEEN 1 AND 100000000),
            instalments_count INTEGER NOT NULL
                CHECK (instalments_count BETWEEN 1 AND 60),
            frequency TEXT NOT NULL CHECK (frequency IN ('weekly', 'monthly')),
            started_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'completed', 'defaulted',
                        'cancelled')),
            cancel_reason TEXT CHECK (cancel_reason IS NULL
                       OR length(cancel_reason) BETWEEN 1 AND 500),
            created_by TEXT NOT NULL, created_at TEXT NOT NULL,
            CHECK ((status = 'cancelled') = (cancel_reason IS NOT NULL)),
            CHECK (total_cents >= instalments_count)
        );
        CREATE TABLE payment_plan_instalments (
            id INTEGER PRIMARY KEY,
            plan_id INTEGER NOT NULL REFERENCES payment_plans(id),
            sequence INTEGER NOT NULL CHECK (sequence BETWEEN 1 AND 60),
            due_on TEXT NOT NULL,
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            paid_on TEXT,
            paid_amount_cents INTEGER CHECK (paid_amount_cents IS NULL
                       OR paid_amount_cents BETWEEN 1 AND amount_cents),
            UNIQUE (plan_id, sequence),
            CHECK ((paid_amount_cents IS NOT NULL
                    AND paid_amount_cents = amount_cents)
                   = (paid_on IS NOT NULL))
        );
        CREATE INDEX credit_account_status_idx
            ON credit_accounts(status, owner_id, id);
        CREATE INDEX debt_chase_owner_idx
            ON debt_chases(owner_id, chased_at, id);
        CREATE INDEX debt_chase_due_idx
            ON debt_chases(next_action_on, owner_id, id);
        CREATE INDEX payment_plan_owner_idx
            ON payment_plans(owner_id, status, started_on, id);
        CREATE INDEX payment_plan_instalment_due_idx
            ON payment_plan_instalments(due_on, plan_id, sequence);
        """,
    ),
)
