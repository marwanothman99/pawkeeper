"""Pharmacy dispensing schema (version 38).

A prescription is one veterinarian's authorisation for one animal to
receive one catalogued medicine at one branch: a dose instruction, a
quantity per fill and a number of repeats, so the total authorised is
``quantity_prescribed * (repeats_authorised + 1)`` and dispensing can
never pass it. The stored status is ``active``, ``completed`` (the
authorised total has been dispensed) or ``cancelled``; ``expired`` is
derived from ``expires_on`` rather than stored, so an active
prescription past its expiry reads expired everywhere without a
sweeper having to run. An optional link to a chronic medication
schedule ties the prescription to the adherence record for the same
drug. The status stamp and reason exist exactly when the prescription
has left ``active``.

A dispensing event is one fill against a prescription, by a named
staff member, with the controlled-drug witness the stock movement
needed and whether the label was printed. Its batch lines snapshot
the lot and expiry each FEFO allocation drew from and link the stock
movement that decremented it, so the label and the register agree
with the ledger even after the batch itself moves on.

A refill request is a client's ask for the next fill over a named
channel; at most one is pending per prescription (the partial unique
index), and the decision stamp, decider and - for a refusal - reason
exist exactly when it has been decided. An approved request may link
the dispensing event that fulfilled it.
"""

from __future__ import annotations

_AUDIT_COLUMNS = """
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,"""
_NOTES_AUDIT_COLUMNS = (
    """
            notes TEXT,"""
    + _AUDIT_COLUMNS
)

PHARMACY_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        38,
        """
        CREATE TABLE prescriptions (
            id INTEGER PRIMARY KEY,
            animal_id INTEGER NOT NULL REFERENCES animals(id),
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            medicine_id INTEGER NOT NULL REFERENCES medicines(id),
            prescriber_id INTEGER NOT NULL REFERENCES staff(id),
            schedule_id INTEGER REFERENCES medication_schedules(id),
            dose_instructions TEXT NOT NULL,
            quantity_per_day INTEGER
                CHECK (quantity_per_day IS NULL
                       OR quantity_per_day BETWEEN 1 AND 1000),
            quantity_prescribed INTEGER NOT NULL
                CHECK (quantity_prescribed BETWEEN 1 AND 100000),
            repeats_authorised INTEGER NOT NULL DEFAULT 0
                CHECK (repeats_authorised BETWEEN 0 AND 12),
            issued_at TEXT NOT NULL,
            expires_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'completed', 'cancelled')),
            status_at TEXT,
            status_reason TEXT,
            warnings TEXT,"""
        + _NOTES_AUDIT_COLUMNS
        + """
            CHECK (expires_on >= substr(issued_at, 1, 10)),
            CHECK ((status = 'active') = (status_at IS NULL)),
            CHECK (status != 'cancelled' OR status_reason IS NOT NULL),
            CHECK (status_at IS NULL OR status_at >= issued_at)
        );
        CREATE INDEX prescription_animal_idx
            ON prescriptions(animal_id, status, issued_at, id);
        CREATE INDEX prescription_branch_idx
            ON prescriptions(branch_id, status, expires_on, id);
        CREATE INDEX prescription_medicine_idx
            ON prescriptions(medicine_id, status, id);
        CREATE INDEX prescription_prescriber_idx
            ON prescriptions(prescriber_id, issued_at, id);
        CREATE TABLE dispensing_events (
            id INTEGER PRIMARY KEY,
            prescription_id INTEGER NOT NULL REFERENCES prescriptions(id),
            dispensed_by INTEGER NOT NULL REFERENCES staff(id),
            dispensed_at TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK (quantity BETWEEN 1 AND 100000),
            label_printed INTEGER NOT NULL DEFAULT 1
                CHECK (label_printed IN (0, 1)),
            witness TEXT,"""
        + _NOTES_AUDIT_COLUMNS
        + """
            CHECK (witness IS NULL OR witness != created_by)
        );
        CREATE INDEX dispensing_prescription_idx
            ON dispensing_events(prescription_id, dispensed_at, id);
        CREATE INDEX dispensing_at_idx
            ON dispensing_events(dispensed_at, id);
        CREATE TABLE dispensing_event_batches (
            id INTEGER PRIMARY KEY,
            event_id INTEGER NOT NULL REFERENCES dispensing_events(id),
            batch_id INTEGER NOT NULL REFERENCES medicine_batches(id),
            movement_id INTEGER NOT NULL UNIQUE REFERENCES stock_movements(id),
            lot TEXT NOT NULL,
            expires_on TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK (quantity >= 1)
        );
        CREATE INDEX dispensing_batch_event_idx
            ON dispensing_event_batches(event_id, id);
        CREATE TABLE refill_requests (
            id INTEGER PRIMARY KEY,
            prescription_id INTEGER NOT NULL REFERENCES prescriptions(id),
            requested_by TEXT NOT NULL,
            channel TEXT NOT NULL
                CHECK (channel IN ('phone', 'in_person', 'email', 'portal')),
            requested_at TEXT NOT NULL,
            quantity_requested INTEGER
                CHECK (quantity_requested IS NULL
                       OR quantity_requested BETWEEN 1 AND 100000),
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'approved', 'refused')),
            decided_by INTEGER REFERENCES staff(id),
            decided_at TEXT,
            decision_reason TEXT,
            dispensing_event_id INTEGER UNIQUE REFERENCES dispensing_events(id),"""
        + _NOTES_AUDIT_COLUMNS
        + """
            CHECK ((status = 'pending') = (decided_at IS NULL)),
            CHECK ((decided_at IS NOT NULL) = (decided_by IS NOT NULL)),
            CHECK (status != 'refused' OR decision_reason IS NOT NULL),
            CHECK (decided_at IS NULL OR decided_at >= requested_at),
            CHECK (dispensing_event_id IS NULL OR status = 'approved')
        );
        CREATE UNIQUE INDEX refill_request_pending_idx
            ON refill_requests(prescription_id) WHERE status = 'pending';
        CREATE INDEX refill_request_status_idx
            ON refill_requests(status, requested_at, id);
        """,
    ),
)
