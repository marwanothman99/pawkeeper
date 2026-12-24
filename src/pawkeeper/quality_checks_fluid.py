"""Data-quality checks over fluid plans and treatment tasks.

An active fluid plan on a closed admission is an error: the
animal left the ward (transfer and death do not close plans) but
the prescription still reads as running. A pending treatment
task more than two hours overdue is a warning while the sheet
can still be caught up. An active plan whose administered volume
is more than a quarter away from what its rate implies - judged
only once at least 50 ml was due, so a just-started plan is not
noise - is a warning to recheck the pump, the chart or the rate.
"""

from __future__ import annotations

from pawkeeper.hospital import ward_joins
from pawkeeper.quality_types import CheckSpec, branch_finding

_PLAN_SOURCE = "fluid_plans p" + ward_joins("p")
_TASK_SOURCE = "treatment_tasks t" + ward_joins("t")
_EXPECTED = (
    "(p.rate_ml_per_kg_hr_tenths * p.weight_kg_tenths / 100.0"
    " * (julianday(:now) - julianday(p.started_at)) * 24)"
)
_ADMINISTERED = (
    "(SELECT COALESCE(SUM(fa.volume_ml), 0) FROM fluid_administrations fa"
    " WHERE fa.plan_id = p.id)"
)

CHECKS: tuple[CheckSpec, ...] = (
    branch_finding(
        "fluid_plan_active_closed_admission",
        "error",
        "fluid_plan",
        "Active fluid plans on closed admissions",
        entity_id="p.id",
        detail="an.name || ' fluid plan ' || p.id || ' is active on '"
        " || a.status || ' admission ' || a.id",
        source=_PLAN_SOURCE,
        where="p.status = 'active'" " AND a.status NOT IN ('admitted', 'stable', 'critical')",
        branch_column="c.branch_id",
        order="p.id",
    ),
    branch_finding(
        "treatment_task_overdue_2h",
        "warning",
        "treatment_task",
        "Pending treatment tasks more than two hours overdue",
        entity_id="t.id",
        detail="an.name || ' ' || t.task_type || ' task due '"
        " || t.scheduled_at || ' is still pending'",
        source=_TASK_SOURCE,
        where="t.status = 'pending' AND t.scheduled_at <"
        " strftime('%Y-%m-%dT%H:%M:%SZ', :now, '-2 hours')",
        branch_column="c.branch_id",
        order="t.id",
    ),
    branch_finding(
        "fluid_plan_variance_high",
        "warning",
        "fluid_plan",
        "Active fluid plans over 25% from expected volume",
        entity_id="p.id",
        detail="an.name || ' fluid plan ' || p.id || ' administered '"
        f" || {_ADMINISTERED} || ' ml against '"
        f" || CAST({_EXPECTED} AS INTEGER) || ' ml expected'",
        source=_PLAN_SOURCE,
        where=f"p.status = 'active' AND {_EXPECTED} >= 50"
        f" AND ABS({_ADMINISTERED} - {_EXPECTED}) > 0.25 * {_EXPECTED}",
        branch_column="c.branch_id",
        order="p.id",
    ),
)
