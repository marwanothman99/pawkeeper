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

from pawkeeper.quality_types import CheckSpec, branch_finding

_COMPLAINT_SOURCE = "complaints c JOIN owners o ON o.id = c.owner_id"
_COMPLAINT_DETAIL = "o.full_name || ' ' || c.category || ' complaint received ' || c.received_at"

CHECKS: tuple[CheckSpec, ...] = (
    branch_finding(
        "complaint_acknowledgement_overdue",
        "warning",
        "complaint",
        "Complaints unacknowledged past the two-day SLA",
        entity_id="c.id",
        detail=_COMPLAINT_DETAIL + " || ' is still unacknowledged'",
        source=_COMPLAINT_SOURCE,
        where="c.status = 'received' AND c.acknowledgement_due_at < :now",
        branch_column="c.branch_id",
        order="c.id",
    ),
    branch_finding(
        "complaint_response_overdue",
        "warning",
        "complaint",
        "Complaints unanswered past the fourteen-day SLA",
        entity_id="c.id",
        detail=_COMPLAINT_DETAIL + " || ' has no substantive response'",
        source=_COMPLAINT_SOURCE,
        where="c.status NOT IN ('responded', 'closed') AND c.response_due_at < :now",
        branch_column="c.branch_id",
        order="c.id",
    ),
    branch_finding(
        "incident_severe_unreviewed",
        "error",
        "incident_report",
        "Severe or fatal incidents unreviewed after seven days",
        entity_id="i.id",
        detail="i.incident_type || ' incident with ' || i.harm_level"
        " || ' harm occurred ' || i.occurred_at || ' and is still unreviewed'",
        source="incident_reports i",
        where="i.status = 'open' AND i.harm_level IN ('severe', 'death')"
        " AND i.occurred_at < strftime('%Y-%m-%dT%H:%M:%SZ', :now, '-7 days')",
        branch_column="i.branch_id",
        order="i.id",
    ),
    branch_finding(
        "incident_action_overdue",
        "warning",
        "incident_action",
        "Corrective actions past their due date",
        entity_id="act.id",
        detail="'action for ' || i.incident_type || ' incident ' || i.id"
        " || ' was due ' || act.due_on || ' and is still open'",
        source="incident_actions act JOIN incident_reports i ON i.id = act.incident_id",
        where="act.completed_on IS NULL AND act.due_on < :today",
        branch_column="i.branch_id",
        order="act.id",
    ),
)
