"""Shared declarations for the data-quality check registry.

A check is data, not code paths scattered through handlers: a stable
code, a severity, the entity its findings name, and one set-based SQL
statement (or, for the two checks that reuse an existing proof, a
probe callable). Every SQL check binds the same named parameters from
``QualityContext.params`` and returns ``entity_id, detail, branch_id``
rows; ``branch_id`` is NULL for findings no branch owns, and those
checks carry ``WHERE :branch_id IS NULL`` so a branch filter excludes
them rather than misattributing them to that branch.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from pawkeeper.results_triage import REASSESSMENT_TARGET_MINUTES
from pawkeeper.store import Store
from pawkeeper.validation import format_instant

SEVERITIES = ("error", "warning", "info")
SEVERITY_ORDER = {name: rank for rank, name in enumerate(SEVERITIES)}

# Staleness thresholds, in one place so docs and tests cite the same
# numbers the SQL binds. Claim ageing is the one operator-tunable
# threshold (insurers differ); the rest are fixed review prompts.
VISIT_OPEN_STALE_DAYS = 2
TREATMENT_PLANNED_STALE_DAYS = 30
LAB_ORDER_STALE_DAYS = 14
IMAGING_REPORT_STALE_DAYS = 2
INVOICE_DRAFT_STALE_DAYS = 30
ESTIMATE_CONVERSION_STALE_DAYS = 14
WEIGHT_STALE_DAYS = 365
DEFAULT_CLAIM_AGEING_DAYS = 30

# A probe finding: (entity, entity_id, detail, branch_id). Probes exist
# only where another module already owns the proof (the controlled
# balance chain, the latest-dose vaccination rule); re-deriving either
# in check SQL would create a second home for the same rule.
ProbeFinding = tuple[str, int, str, int | None]
Probe = Callable[[Store, "QualityContext"], list[ProbeFinding]]


@dataclass(frozen=True)
class QualityContext:
    """The instant checks judge against, plus the active filters."""

    as_of: datetime
    branch_id: int | None = None
    claim_ageing_days: int = DEFAULT_CLAIM_AGEING_DAYS

    def params(self) -> dict[str, Any]:
        """Every named parameter any check SQL may bind, computed once."""
        return {
            "now": format_instant(self.as_of),
            "today": self.as_of.date().isoformat(),
            "branch_id": self.branch_id,
            "visit_open_before": format_instant(self.as_of - timedelta(days=VISIT_OPEN_STALE_DAYS)),
            "treatment_before": format_instant(
                self.as_of - timedelta(days=TREATMENT_PLANNED_STALE_DAYS)
            ),
            "lab_before": format_instant(self.as_of - timedelta(days=LAB_ORDER_STALE_DAYS)),
            "imaging_before": format_instant(
                self.as_of - timedelta(days=IMAGING_REPORT_STALE_DAYS)
            ),
            "draft_before": format_instant(self.as_of - timedelta(days=INVOICE_DRAFT_STALE_DAYS)),
            "estimate_before": format_instant(
                self.as_of - timedelta(days=ESTIMATE_CONVERSION_STALE_DAYS)
            ),
            "weight_before": format_instant(self.as_of - timedelta(days=WEIGHT_STALE_DAYS)),
            "claim_before": format_instant(self.as_of - timedelta(days=self.claim_ageing_days)),
            # Triage reassessment targets by category - 1, bound as
            # JSON so the check SQL reads the scale's own numbers.
            "triage_targets": json.dumps(
                [REASSESSMENT_TARGET_MINUTES[c] for c in sorted(REASSESSMENT_TARGET_MINUTES)]
            ),
        }


@dataclass(frozen=True)
class CheckSpec:
    """One declarative data-quality check.

    Exactly one of ``sql`` / ``probe`` is set. ``branch_scoped`` says
    findings carry a real branch, so the check still runs under a
    ``--branch`` filter; unscoped checks are skipped there.
    ``repairable`` marks the few checks with a safe, explicit repair.
    """

    code: str
    severity: str
    entity: str
    description: str
    sql: str | None = None
    probe: Probe | None = None
    branch_scoped: bool = False
    repairable: bool = False


def _sql_check(
    code: str,
    severity: str,
    entity: str,
    description: str,
    suffix: str,
    *,
    branch_scoped: bool,
    repairable: bool = False,
) -> CheckSpec:
    return CheckSpec(
        code=code,
        severity=severity,
        entity=entity,
        description=description,
        branch_scoped=branch_scoped,
        repairable=repairable,
        sql=suffix,
    )


def branch_check(
    code: str,
    severity: str,
    entity: str,
    description: str,
    sql: str,
    *,
    branch_column: str = "branch_id",
    order: str = "entity_id",
) -> CheckSpec:
    """One branch-scoped check; the branch filter is appended here.

    The finding carries its branch, so the
    ``(:branch_id IS NULL OR <branch_column> = :branch_id)`` clause
    and the ordering are written once; each check supplies only its
    code, severity, entity, description and the SELECT up to its
    WHERE conditions. ``branch_column`` and ``order`` are closed
    literals naming the check's own table alias.
    """
    return _sql_check(
        code,
        severity,
        entity,
        description,
        sql + f" AND (:branch_id IS NULL OR {branch_column} = :branch_id)" f" ORDER BY {order}",
        branch_scoped=True,
    )


def branch_finding(
    code: str,
    severity: str,
    entity: str,
    description: str,
    *,
    entity_id: str,
    detail: str,
    source: str,
    where: str,
    branch_column: str,
    order: str,
) -> CheckSpec:
    """One branch-scoped finding check from its varying parts.

    Every such check selects ``entity_id, detail, branch_id``;
    the head and aliases live here, and each check supplies only
    its id expression, detail expression, FROM/JOIN source and
    WHERE conditions - all closed literals, values bound.
    """
    return branch_check(
        code,
        severity,
        entity,
        description,
        # Closed literal fragments from the check declarations.
        f"SELECT {entity_id} AS entity_id, {detail} AS detail,"  # noqa: S608
        f" {branch_column} AS branch_id FROM {source} WHERE {where}",
        branch_column=branch_column,
        order=order,
    )


def unscoped_check(
    code: str,
    severity: str,
    entity: str,
    description: str,
    sql: str,
    *,
    order: str = "entity_id",
    repairable: bool = False,
) -> CheckSpec:
    """One check no branch owns; the branch exclusion is appended here.

    Unscoped findings carry ``branch_id`` NULL and are skipped under
    a branch filter rather than misattributed, so the
    ``AND :branch_id IS NULL`` clause and the ordering are written
    once; each check supplies only its SELECT up to its WHERE
    conditions.
    """
    return _sql_check(
        code,
        severity,
        entity,
        description,
        sql + f" AND :branch_id IS NULL ORDER BY {order}",
        branch_scoped=False,
        repairable=repairable,
    )


# One declarative check row: code, severity, entity, description,
# SQL (``None`` for a probe check), branch column, order, repairable
# and an optional probe. The branch column encodes how the branch
# filter applies: a column name means the check is branch-scoped
# and the filter is appended (``branch_check``); ``None`` with an
# order means unscoped (``unscoped_check``); ``""`` or ``None``
# with no order means the SQL already carries its own filter and
# ordering (a direct ``CheckSpec``, branch-scoped exactly when the
# column is ``""``).
CheckRow = (
    tuple[str, str, str, str, str | None, str | None, str | None, bool]
    | tuple[str, str, str, str, str | None, str | None, str | None, bool, Probe | None]
)


def check_table(rows: tuple[CheckRow, ...]) -> tuple[CheckSpec, ...]:
    """Build a module's check registry from its declarative rows.

    Every ``quality_checks_*`` module is a table of rows in this
    shape; the construction each row repeated - which builder, the
    keyword names, the defaults - lives here once. A branch column
    or an unscoped order routes through the matching builder, which
    appends its filter and ordering to the row's SQL; anything else
    is a direct spec whose SQL already carries both.
    """
    checks = []
    for row in rows:
        code, severity, entity, description, sql, branch_column, order, repairable = row[:8]
        probe = row[8] if len(row) > 8 else None
        if probe is None and branch_column:
            checks.append(
                branch_check(
                    code,
                    severity,
                    entity,
                    description,
                    sql or "",
                    branch_column=branch_column,
                    order=order or "entity_id",
                )
            )
        elif probe is None and order is not None:
            checks.append(
                unscoped_check(
                    code,
                    severity,
                    entity,
                    description,
                    sql or "",
                    order=order,
                    repairable=repairable,
                )
            )
        else:
            checks.append(
                CheckSpec(
                    code=code,
                    severity=severity,
                    entity=entity,
                    description=description,
                    sql=None if probe is not None else sql,
                    probe=probe,
                    branch_scoped=branch_column == "",
                    repairable=repairable,
                )
            )
    return tuple(checks)
