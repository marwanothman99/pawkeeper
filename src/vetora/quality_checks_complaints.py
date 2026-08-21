"""Data-quality checks over complaints and clinical incidents.

The complaint checks judge the stored SLA due instants against
the run instant: unacknowledged past two days and unanswered
past fourteen are both warnings, because the client is still
waiting either way. A severe or fatal incident still unreviewed
after seven days is an error - governance cannot see what nobody
has reviewed - and a corrective action past its due date is a
warning until somebody completes or re-agrees it.
"""

from __future__ import annotations

from vetora.quality_types import CheckSpec, branch_check

CHECKS: tuple[CheckSpec, ...] = (
    branch_check(
        "complaint_acknowledgement_overdue",
        "warning",
        "complaint",
        "Complaints unacknowledged past the two-day SLA",
        "SELECT c.id AS entity_id,"
        " o.full_name || ' ' || c.category || ' complaint received '"
        " || c.received_at || ' is still unacknowledged' AS detail,"
        " c.branch_id AS branch_id FROM complaints c"
        " JOIN owners o ON o.id = c.owner_id"
        " WHERE c.status = 'received' AND c.acknowledgement_due_at < :now",
        branch_column="c.branch_id",
        order="c.id",
    ),
    branch_check(
        "complaint_response_overdue",
        "warning",
        "complaint",
        "Complaints unanswered past the fourteen-day SLA",
        "SELECT c.id AS entity_id,"
        " o.full_name || ' ' || c.category || ' complaint received '"
        " || c.received_at || ' has no substantive response' AS detail,"
        " c.branch_id AS branch_id FROM complaints c"
        " JOIN owners o ON o.id = c.owner_id"
        " WHERE c.status NOT IN ('responded', 'closed')"
        " AND c.response_due_at < :now",
        branch_column="c.branch_id",
        order="c.id",
    ),
    branch_check(
        "incident_severe_unreviewed",
        "error",
        "incident_report",
        "Severe or fatal incidents unreviewed after seven days",
        "SELECT i.id AS entity_id,"
        " i.incident_type || ' incident with ' || i.harm_level"
        " || ' harm occurred ' || i.occurred_at"
        " || ' and is still unreviewed' AS detail,"
        " i.branch_id AS branch_id FROM incident_reports i"
        " WHERE i.status = 'open'"
        " AND i.harm_level IN ('severe', 'death')"
        " AND i.occurred_at < datetime(:now, '-7 days')",
        branch_column="i.branch_id",
        order="i.id",
    ),
    branch_check(
        "incident_action_overdue",
        "warning",
        "incident_action",
        "Corrective actions past their due date",
        "SELECT act.id AS entity_id,"
        " 'action for ' || i.incident_type || ' incident ' || i.id"
        " || ' was due ' || act.due_on || ' and is still open' AS detail,"
        " i.branch_id AS branch_id FROM incident_actions act"
        " JOIN incident_reports i ON i.id = act.incident_id"
        " WHERE act.completed_on IS NULL AND act.due_on < :today",
        branch_column="i.branch_id",
        order="act.id",
    ),
)
