"""Data-quality checks over pet health plans.

Arrears older than thirty days are a collections prompt, not yet
an error; entitlement overuse should be impossible through the
domain, so a finding means rows were written around it and is an
error; and an enrolled animal that has since died needs an
explicit cancellation with its settlement, because recording a
death never auto-cancels a subscription the client is still
paying for. The overuse check probes the entitlement module's
own window arithmetic rather than re-deriving term years in SQL.
"""

from __future__ import annotations

from vetora.health_plan_entitlements import entitlement_overuse
from vetora.quality_types import CheckSpec, ProbeFinding, QualityContext, branch_check
from vetora.store import Store


def _entitlement_overuse(store: Store, context: QualityContext) -> list[ProbeFinding]:
    return [
        ("plan_enrolment", enrolment_id, detail, branch_id)
        for enrolment_id, detail, branch_id in entitlement_overuse(
            store, branch_id=context.branch_id
        )
    ]


CHECKS: tuple[CheckSpec, ...] = (
    branch_check(
        "health_plan_arrears_over_30_days",
        "warning",
        "plan_payment",
        "Health plan instalments unpaid more than 30 days past due",
        "SELECT pay.id AS entity_id,"
        " a.name || ' (' || p.code || ') instalment ' || pay.sequence"
        " || ' due ' || pay.due_on || ' is still unpaid' AS detail,"
        " e.branch_id AS branch_id FROM plan_payments pay"
        " JOIN plan_enrolments e ON e.id = pay.enrolment_id"
        " JOIN animals a ON a.id = e.animal_id"
        " JOIN health_plans p ON p.id = e.plan_id"
        " WHERE pay.paid_on IS NULL"
        " AND e.status IN ('active', 'paused')"
        " AND pay.due_on < date(:today, '-30 days')",
        branch_column="e.branch_id",
        order="pay.id",
    ),
    CheckSpec(
        code="health_plan_entitlement_overuse",
        severity="error",
        entity="plan_enrolment",
        description="Entitlement usage beyond the included count in a term year",
        branch_scoped=True,
        probe=_entitlement_overuse,
    ),
    branch_check(
        "health_plan_deceased_enrolled",
        "warning",
        "plan_enrolment",
        "Open health plan enrolments for deceased animals",
        "SELECT e.id AS entity_id,"
        " a.name || ' is deceased (' || d.manner || ' death recorded '"
        " || d.died_at || ') but health plan ' || p.code"
        " || ' enrolment is still ' || e.status AS detail,"
        " e.branch_id AS branch_id FROM plan_enrolments e"
        " JOIN animals a ON a.id = e.animal_id"
        " JOIN health_plans p ON p.id = e.plan_id"
        " JOIN death_records d ON d.animal_id = e.animal_id"
        " WHERE e.status IN ('active', 'paused') AND e.ends_on >= :today",
        branch_column="e.branch_id",
        order="e.id",
    ),
)
