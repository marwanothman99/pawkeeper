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

from vetora.quality_types import CheckSpec, check_table

_PLAN_SOURCE = (
    "fluid_plans p JOIN admissions a ON a.id = p.admission_id"
    " JOIN animals an ON an.id = p.animal_id"
    " JOIN ward_cages c ON c.id = a.cage_id"
)
_EXPECTED = (
    "(p.rate_ml_per_kg_hr_tenths * p.weight_kg_tenths / 100.0"
    " * (julianday(:now) - julianday(p.started_at)) * 24)"
)
_ADMINISTERED = (
    "(SELECT COALESCE(SUM(fa.volume_ml), 0) FROM fluid_administrations fa"
    " WHERE fa.plan_id = p.id)"
)

CHECKS: tuple[CheckSpec, ...] = check_table(
    (
        (
            "fluid_plan_active_closed_admission",
            "error",
            "fluid_plan",
            "Active fluid plans on closed admissions",
            "SELECT p.id AS entity_id,"  # noqa: S608 - closed literals
            " an.name || ' fluid plan ' || p.id || ' is active on '"
            " || a.status || ' admission ' || a.id AS detail,"
            f" c.branch_id AS branch_id FROM {_PLAN_SOURCE}"
            " WHERE p.status = 'active'"
            " AND a.status NOT IN ('admitted', 'stable', 'critical')",
            "c.branch_id",
            "p.id",
            False,
        ),
        (
            "treatment_task_overdue_2h",
            "warning",
            "treatment_task",
            "Pending treatment tasks more than two hours overdue",
            "SELECT t.id AS entity_id,"
            " an.name || ' ' || t.task_type || ' task due '"
            " || t.scheduled_at || ' is still pending' AS detail,"
            " c.branch_id AS branch_id FROM treatment_tasks t"
            " JOIN admissions a ON a.id = t.admission_id"
            " JOIN animals an ON an.id = t.animal_id"
            " JOIN ward_cages c ON c.id = a.cage_id"
            " WHERE t.status = 'pending'"
            " AND t.scheduled_at < strftime('%Y-%m-%dT%H:%M:%SZ', :now, '-2 hours')",
            "c.branch_id",
            "t.id",
            False,
        ),
        (
            "fluid_plan_variance_high",
            "warning",
            "fluid_plan",
            "Active fluid plans over 25% from expected volume",
            "SELECT p.id AS entity_id,"  # noqa: S608 - closed literals
            " an.name || ' fluid plan ' || p.id || ' administered '"
            f" || {_ADMINISTERED} || ' ml against '"
            f" || CAST({_EXPECTED} AS INTEGER) || ' ml expected' AS detail,"
            f" c.branch_id AS branch_id FROM {_PLAN_SOURCE}"
            f" WHERE p.status = 'active' AND {_EXPECTED} >= 50"
            f" AND ABS({_ADMINISTERED} - {_EXPECTED}) > 0.25 * {_EXPECTED}",
            "c.branch_id",
            "p.id",
            False,
        ),
    )
)
