"""Typed insurance result shapes; see ``pawkeeper.results``.

Keys mirror the insurer and policy SELECT lists plus the derived
shapes presented beside them: a policy's formatted money twins of
its stored cents, its exclusions and claim usage in the detail
composite, and the exclusion acknowledgement ``add_exclusion``
returns. The policy converter derives the money twins; the rest are
plain ``row_converter`` shapes, the insurer's presenting its 0/1
active flag as a boolean.
"""

from __future__ import annotations

import sqlite3
from typing import TypedDict, cast

from pawkeeper.common import row_converter
from pawkeeper.money import add_formatted_cents
from pawkeeper.results import ActiveResult, AnimalRefResult, AuditedResult, CreatedResult


class Insurer(CreatedResult, ActiveResult):
    id: int
    name: str
    email: str | None
    phone: str | None


class Policy(AuditedResult, AnimalRefResult):
    id: int
    insurer_id: int
    insurer_name: str
    owner_id: int
    policy_number: str
    coverage_percent: int
    annual_limit_cents: int
    annual_limit: str
    deductible_cents: int
    deductible: str
    excess_cents: int
    excess: str
    copay_percent: int
    starts_on: str
    ends_on: str
    status: str
    status_reason: str | None


class PolicyExclusion(CreatedResult):
    id: int
    policy_id: int
    kind: str
    pattern: str


class ExclusionAdded(TypedDict):
    id: int
    policy_id: int
    kind: str
    pattern: str


class PolicyUsage(TypedDict):
    claims: int
    committed_cents: int
    deductible_applied_cents: int


class ClaimEligibility(TypedDict):
    """The eligible-amount figures one claim computation derives."""

    deductible_applied_cents: int
    excess_applied_cents: int
    eligible_cents: int
    deductible_remaining_cents: int
    limit_remaining_cents: int


class PolicyDetail(TypedDict):
    policy: Policy
    exclusions: list[PolicyExclusion]
    usage: PolicyUsage


def policy_from_row(row: sqlite3.Row) -> Policy:
    return cast(
        Policy,
        add_formatted_cents(dict(row), "annual_limit_cents", "deductible_cents", "excess_cents"),
    )


insurer_from_row = row_converter(Insurer, "active")
exclusion_from_row = row_converter(PolicyExclusion)
usage_from_row = row_converter(PolicyUsage)
