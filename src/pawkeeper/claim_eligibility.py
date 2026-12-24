"""Eligible-amount arithmetic for one claim against its policy.

Order (see ``pawkeeper.claims``): claimable after exclusions, minus the
policy-year deductible still remaining, minus the per-claim excess,
times coverage percent floored, times (100 - co-pay percent) floored,
capped at the annual limit still remaining in the policy year that
contains the incident. In-flight claims reserve eligible + deductible;
decided claims commit approved; drafts and denied claims commit
nothing, so a denied claim frees its deductible and limit again.
"""

from __future__ import annotations

from datetime import date

from pawkeeper.calendar_dates import anniversary_window
from pawkeeper.results_insurance import ClaimEligibility, Policy
from pawkeeper.store import Store
from pawkeeper.validation import parse_date


def _policy_year(policy: Policy, incident: date) -> tuple[str, str]:
    """The policy-year window [start, end) containing the incident."""
    start = parse_date(policy["starts_on"], field="starts on")
    window_start, window_end = anniversary_window(start, incident)
    return window_start.isoformat(), window_end.isoformat()


def recompute_eligibility(
    store: Store,
    policy: Policy,
    *,
    claim_id: int | None,
    incident_on: str,
    claimable_cents: int,
) -> ClaimEligibility:
    window_start, window_end = _policy_year(policy, parse_date(incident_on, field="incident on"))
    prior = store.connection.execute(
        "SELECT COALESCE(SUM(deductible_applied_cents), 0) AS deductible_used,"
        " COALESCE(SUM(CASE WHEN status IN ('submitted', 'under_review')"
        "   THEN eligible_cents ELSE approved_cents END), 0) AS limit_used"
        " FROM claims WHERE policy_id = ? AND (? IS NULL OR id != ?)"
        " AND incident_on >= ? AND incident_on < ?"
        " AND status NOT IN ('draft', 'denied')"
        " AND NOT (status = 'closed' AND approved_cents IS NULL)",
        (policy["id"], claim_id, claim_id, window_start, window_end),
    ).fetchone()
    deductible_remaining = max(int(policy["deductible_cents"]) - int(prior["deductible_used"]), 0)
    limit_remaining = max(int(policy["annual_limit_cents"]) - int(prior["limit_used"]), 0)
    deductible_applied = min(claimable_cents, deductible_remaining)
    after_deductible = claimable_cents - deductible_applied
    excess_applied = min(after_deductible, int(policy["excess_cents"]))
    after_excess = after_deductible - excess_applied
    covered = after_excess * int(policy["coverage_percent"]) // 100
    after_copay = covered * (100 - int(policy["copay_percent"])) // 100
    return {
        "deductible_applied_cents": deductible_applied,
        "excess_applied_cents": excess_applied,
        "eligible_cents": min(after_copay, limit_remaining),
        "deductible_remaining_cents": deductible_remaining,
        "limit_remaining_cents": limit_remaining,
    }
