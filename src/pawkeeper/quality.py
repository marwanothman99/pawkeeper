"""Data-quality checks: typed findings over the whole database.

The registry is declarative (see ``quality_types`` and the
``quality_checks_*`` modules by area): each check is one set-based
SQL statement or a probe reusing an existing proof, so a run is a
bounded number of queries however large the tables grow - no N+1, no
whole-table loads into Python. Findings are typed (severity, code,
entity, entity_id, detail, branch) and summarised by severity and
code. Nothing here mutates; repairs live in ``quality_repairs`` and
only ever run behind an explicit ``--apply``.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Any

from pawkeeper.branches import branch_filter_id
from pawkeeper.errors import ValidationError
from pawkeeper.quality_checks_care import CHECKS as _CARE
from pawkeeper.quality_checks_clinical import CHECKS as _CLINICAL
from pawkeeper.quality_checks_complaints import CHECKS as _COMPLAINTS
from pawkeeper.quality_checks_credit import CHECKS as _CREDIT
from pawkeeper.quality_checks_equipment import CHECKS as _EQUIPMENT
from pawkeeper.quality_checks_finance import CHECKS as _FINANCE
from pawkeeper.quality_checks_fluid import CHECKS as _FLUID
from pawkeeper.quality_checks_health_plans import CHECKS as _HEALTH_PLANS
from pawkeeper.quality_checks_operations import CHECKS as _OPERATIONS
from pawkeeper.quality_checks_registry import CHECKS as _REGISTRY
from pawkeeper.quality_checks_stock import CHECKS as _STOCK
from pawkeeper.quality_checks_travel import CHECKS as _TRAVEL
from pawkeeper.quality_checks_workforce import CHECKS as _WORKFORCE
from pawkeeper.quality_types import (
    DEFAULT_CLAIM_AGEING_DAYS,
    SEVERITIES,
    SEVERITY_ORDER,
    CheckSpec,
    QualityContext,
)
from pawkeeper.store import Store
from pawkeeper.validation import format_instant, parse_instant, require_choice

ALL_CHECKS: tuple[CheckSpec, ...] = (
    _REGISTRY
    + _CLINICAL
    + _CARE
    + _FINANCE
    + _STOCK
    + _OPERATIONS
    + _EQUIPMENT
    + _WORKFORCE
    + _HEALTH_PLANS
    + _COMPLAINTS
    + _TRAVEL
    + _FLUID
    + _CREDIT
)
_BY_CODE = {spec.code: spec for spec in ALL_CHECKS}


def list_checks() -> list[dict[str, Any]]:
    """The check catalogue: code, severity, entity and repair support."""
    return [
        {
            "code": spec.code,
            "severity": spec.severity,
            "entity": spec.entity,
            "description": spec.description,
            "branch_scoped": spec.branch_scoped,
            "repairable": spec.repairable,
        }
        for spec in sorted(ALL_CHECKS, key=lambda item: (SEVERITY_ORDER[item.severity], item.code))
    ]


def check_spec(code: str) -> CheckSpec:
    """One check by code; an unknown code is unusable input (exit 2)."""
    spec = _BY_CODE.get(code)
    if spec is None:
        known = ", ".join(sorted(_BY_CODE))
        raise ValidationError(f"unknown quality check {code!r}; known checks: {known}")
    return spec


def _selected(checks: list[str] | None, severities: list[str] | None) -> list[CheckSpec]:
    if checks:
        wanted = set(checks)
        unknown = wanted - set(_BY_CODE)
        if unknown:
            raise ValidationError(
                f"unknown quality check(s): {', '.join(sorted(unknown))};"
                " run 'quality list-checks'"
            )
        selected = [spec for spec in ALL_CHECKS if spec.code in wanted]
    else:
        selected = list(ALL_CHECKS)
    if severities:
        for severity in severities:
            require_choice(severity, SEVERITIES, field="severity")
        selected = [spec for spec in selected if spec.severity in severities]
    return selected


def run_quality(
    store: Store,
    *,
    as_of: str | None = None,
    checks: list[str] | None = None,
    severities: list[str] | None = None,
    branch: str | int | None = None,
    claim_ageing_days: int = DEFAULT_CLAIM_AGEING_DAYS,
) -> dict[str, Any]:
    """Run the selected checks and return findings plus summary counts.

    ``as_of`` defaults to now; passing it makes a run reproducible
    (and lets a practice ask what was stale at month end). A branch
    filter runs only branch-scoped checks: findings no branch owns
    are excluded, never attributed to the filtered branch.
    """
    if not 1 <= claim_ageing_days <= 3650:
        raise ValidationError("claim ageing days must be between 1 and 3650")
    moment = parse_instant(as_of, field="as of") if as_of else datetime.now(timezone.utc)
    branch_id = branch_filter_id(store, branch)
    context = QualityContext(as_of=moment, branch_id=branch_id, claim_ageing_days=claim_ageing_days)
    params = context.params()
    # Branches are a handful of rows; one query maps every finding's
    # branch_id to its code without a lookup per finding.
    branch_codes = {
        int(row["id"]): str(row["code"])
        for row in store.connection.execute("SELECT id, code FROM branches").fetchall()
    }
    findings: list[dict[str, Any]] = []
    ran: list[str] = []
    for spec in _selected(checks, severities):
        if branch_id is not None and not spec.branch_scoped:
            continue
        ran.append(spec.code)
        rows: list[dict[str, Any]]
        if spec.probe is not None:
            rows = [
                {
                    "entity": entity,
                    "entity_id": entity_id,
                    "detail": detail,
                    "branch_id": row_branch,
                }
                for entity, entity_id, detail, row_branch in spec.probe(store, context)
            ]
        else:
            if spec.sql is None:  # catalogue invariant, pinned by tests
                raise ValidationError(f"check {spec.code} declares neither sql nor probe")
            rows = [
                {"entity": spec.entity, **dict(row)}
                for row in store.connection.execute(spec.sql, params).fetchall()
            ]
        for row in rows:
            findings.append(
                {
                    "severity": spec.severity,
                    "code": spec.code,
                    "entity": row["entity"],
                    "entity_id": int(row["entity_id"]),
                    "detail": str(row["detail"]),
                    "branch_id": row["branch_id"],
                    "branch_code": branch_codes.get(row["branch_id"])
                    if row["branch_id"] is not None
                    else None,
                }
            )
    findings.sort(
        key=lambda item: (
            SEVERITY_ORDER[str(item["severity"])],
            str(item["code"]),
            int(item["entity_id"]),
        )
    )
    by_severity = Counter(str(item["severity"]) for item in findings)
    by_code = Counter(str(item["code"]) for item in findings)
    return {
        "as_of": format_instant(moment),
        "branch": branch_codes.get(branch_id) if branch_id is not None else None,
        "checks_run": ran,
        "total": len(findings),
        "error_count": by_severity.get("error", 0),
        "warning_count": by_severity.get("warning", 0),
        "info_count": by_severity.get("info", 0),
        "by_severity": {name: by_severity.get(name, 0) for name in SEVERITIES},
        "by_code": dict(sorted(by_code.items())),
        "findings": findings,
    }


def quality_counts(store: Store, *, as_of: str | None = None) -> dict[str, int]:
    """Error/warning/info counts only, for health and summary reports."""
    result = run_quality(store, as_of=as_of)
    return {
        "quality_error_count": int(result["error_count"]),
        "quality_warning_count": int(result["warning_count"]),
        "quality_info_count": int(result["info_count"]),
    }
