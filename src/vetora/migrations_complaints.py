"""Complaint, feedback and clinical incident schema (version 43).

A complaint is one client's grievance about one branch, optionally
about one animal of theirs: how it arrived (channel), what it is
about (category), how serious it is (severity) and the lifecycle
received -> acknowledged -> investigating -> responded -> closed,
with escalated reachable from every open state and back to
investigating or responded. The acknowledgement and response due
instants are derived from ``received_at`` at creation (two and
fourteen days) and stored, so the overdue lists stay set-based;
the stamps beside them record when each step actually happened.
Resolution text arrives with the response, a goodwill gesture in
integer cents only at closing, and a closed complaint is
immutable - the CHECKs below mirror those rules for raw writes.

A feedback survey is one client's rating of one branch after a
visit: a 1-5 rating always, an optional 0-10 NPS score, the visit
named as free text (surveys arrive from outside systems that do
not know visit ids) and the source it came through. NPS and
rating averages are derived in SQL at read time, never stored.

An incident report is a clinical safety event at one branch -
medication, anaesthesia, surgical, fall, escape, equipment or
other - with a harm level from near miss to death, reported by a
named staff member and reviewed by another pair of eyes before
its corrective actions can be signed complete. Actions are the
follow-up work the review agreed: an owner, a due date and a
completion date, overdue while the last is NULL and the due date
has passed.
"""

from __future__ import annotations

COMPLAINT_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        43,
        """
        CREATE TABLE complaints (
            id INTEGER PRIMARY KEY,
            owner_id INTEGER NOT NULL REFERENCES owners(id),
            animal_id INTEGER REFERENCES animals(id),
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            received_at TEXT NOT NULL,
            channel TEXT NOT NULL
                CHECK (channel IN ('phone', 'email', 'in_person',
                                   'letter', 'online', 'other')),
            category TEXT NOT NULL
                CHECK (category IN ('clinical', 'billing',
                                    'communication', 'facilities',
                                    'other')),
            severity TEXT NOT NULL DEFAULT 'medium'
                CHECK (severity IN ('low', 'medium', 'high',
                                    'critical')),
            description TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'received'
                CHECK (status IN ('received', 'acknowledged',
                                  'investigating', 'responded',
                                  'closed', 'escalated')),
            assigned_to INTEGER REFERENCES staff(id),
            acknowledgement_due_at TEXT NOT NULL,
            acknowledged_at TEXT,
            response_due_at TEXT NOT NULL,
            responded_at TEXT,
            escalated_at TEXT,
            resolution TEXT,
            goodwill_cents INTEGER
                CHECK (goodwill_cents IS NULL
                       OR goodwill_cents BETWEEN 0 AND 10000000),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (acknowledgement_due_at >= received_at),
            CHECK (response_due_at >= acknowledgement_due_at),
            CHECK (acknowledged_at IS NULL
                   OR acknowledged_at >= received_at),
            CHECK (responded_at IS NULL OR responded_at >= received_at),
            CHECK (escalated_at IS NULL OR escalated_at >= received_at),
            CHECK ((status = 'received') = (acknowledged_at IS NULL)
                   OR status = 'escalated'),
            CHECK (status NOT IN ('responded', 'closed')
                   OR (responded_at IS NOT NULL
                       AND resolution IS NOT NULL
                       AND acknowledged_at IS NOT NULL)),
            CHECK (status IN ('responded', 'closed', 'escalated')
                   OR (responded_at IS NULL AND resolution IS NULL)),
            CHECK (status <> 'escalated' OR escalated_at IS NOT NULL),
            CHECK (goodwill_cents IS NULL OR status = 'closed')
        );
        CREATE INDEX complaint_branch_idx
            ON complaints(branch_id, status, received_at, id);
        CREATE INDEX complaint_owner_idx
            ON complaints(owner_id, received_at, id);
        CREATE INDEX complaint_ack_due_idx
            ON complaints(status, acknowledgement_due_at, id);
        CREATE INDEX complaint_response_due_idx
            ON complaints(status, response_due_at, id);
        CREATE INDEX complaint_assigned_idx
            ON complaints(assigned_to, status, received_at, id);
        CREATE TABLE feedback_surveys (
            id INTEGER PRIMARY KEY,
            owner_id INTEGER NOT NULL REFERENCES owners(id),
            animal_id INTEGER REFERENCES animals(id),
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            visit_reference TEXT,
            rating INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
            nps_score INTEGER
                CHECK (nps_score IS NULL OR nps_score BETWEEN 0 AND 10),
            comment TEXT,
            submitted_at TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'in_clinic'
                CHECK (source IN ('in_clinic', 'email', 'sms', 'phone',
                                  'online', 'other')),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX feedback_branch_idx
            ON feedback_surveys(branch_id, submitted_at, id);
        CREATE INDEX feedback_owner_idx
            ON feedback_surveys(owner_id, submitted_at, id);
        CREATE TABLE incident_reports (
            id INTEGER PRIMARY KEY,
            branch_id INTEGER NOT NULL REFERENCES branches(id),
            reported_by INTEGER NOT NULL REFERENCES staff(id),
            occurred_at TEXT NOT NULL,
            incident_type TEXT NOT NULL
                CHECK (incident_type IN ('medication', 'anaesthesia',
                                         'surgical', 'fall', 'escape',
                                         'equipment', 'other')),
            harm_level TEXT NOT NULL
                CHECK (harm_level IN ('none', 'near_miss', 'minor',
                                      'moderate', 'severe', 'death')),
            animal_id INTEGER REFERENCES animals(id),
            description TEXT NOT NULL,
            contributing_factors TEXT,
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'reviewed',
                                  'actions_complete')),
            reviewer_id INTEGER REFERENCES staff(id),
            reviewed_at TEXT,
            review_notes TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (reviewed_at IS NULL OR reviewed_at >= occurred_at),
            CHECK ((status = 'open') = (reviewed_at IS NULL)),
            CHECK ((status = 'open') = (reviewer_id IS NULL)),
            CHECK (status <> 'open' OR review_notes IS NULL)
        );
        CREATE INDEX incident_branch_idx
            ON incident_reports(branch_id, status, occurred_at, id);
        CREATE INDEX incident_harm_idx
            ON incident_reports(harm_level, status, occurred_at, id);
        CREATE INDEX incident_animal_idx
            ON incident_reports(animal_id, occurred_at, id);
        CREATE TABLE incident_actions (
            id INTEGER PRIMARY KEY,
            incident_id INTEGER NOT NULL REFERENCES incident_reports(id),
            action TEXT NOT NULL,
            owner_staff_id INTEGER NOT NULL REFERENCES staff(id),
            due_on TEXT NOT NULL,
            completed_on TEXT,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX incident_action_incident_idx
            ON incident_actions(incident_id, completed_on, due_on, id);
        CREATE INDEX incident_action_owner_idx
            ON incident_actions(owner_staff_id, completed_on, due_on, id);
        """,
    ),
)
