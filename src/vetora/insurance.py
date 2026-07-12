"""Insurers and per-animal insurance policies.

A policy belongs to one animal and one insurer; its number is unique
per insurer (the same number at two insurers is two policies). Terms
are stored as the insurer states them: coverage percent, annual limit
and deductible in integer cents, a fixed per-claim excess, and a co-pay
percent the owner bears after coverage. How those terms combine into
an eligible amount is ``vetora.claims``' documented arithmetic.
Pre-existing condition exclusions are explicit rows: a diagnosis code
(exact, case-insensitive) or a text pattern matched as a
case-insensitive substring of a claim line's description.
"""

from __future__ import annotations

from vetora.common import (
    audit_now,
    fetch_filtered,
    fetch_result,
    fetch_results,
    insert_or_conflict,
    mutation,
    now_iso,
    result_getter,
)
from vetora.common_guards import require_transition
from vetora.errors import InvalidStateError, ValidationError
from vetora.money import parse_cents, require_non_negative
from vetora.registry import get_animal
from vetora.results_insurance import (
    ExclusionAdded,
    Insurer,
    Policy,
    PolicyDetail,
    exclusion_from_row,
    insurer_from_row,
    policy_from_row,
    usage_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_phone,
    optional_text,
    parse_date,
    require_actor,
    require_choice,
    require_email,
    require_text,
)

POLICY_STATUSES = ("active", "lapsed", "cancelled")
EXCLUSION_KINDS = ("diagnosis_code", "text")

_POLICY_SELECT = (
    "SELECT p.id, p.insurer_id, i.name AS insurer_name, p.animal_id,"
    " a.name AS animal_name, a.owner_id, p.policy_number, p.coverage_percent,"
    " p.annual_limit_cents, p.deductible_cents, p.excess_cents, p.copay_percent,"
    " p.starts_on, p.ends_on, p.status, p.status_reason, p.created_by, p.created_at"
    " FROM policies p JOIN insurers i ON i.id = p.insurer_id"
    " JOIN animals a ON a.id = p.animal_id"
)


def create_insurer(
    store: Store,
    *,
    actor: str,
    name: str,
    email: str | None = None,
    phone: str | None = None,
) -> Insurer:
    with mutation(store, actor) as actor:
        clean_name = require_text(name, field="insurer name", max_length=120)
        clean_email = require_email(email, field="insurer email") if email else None
        clean_phone = optional_phone(phone, field="insurer phone")
        insurer_id = insert_or_conflict(
            store,
            "INSERT INTO insurers (name, email, phone, created_at) VALUES (?, ?, ?, ?)",
            (clean_name, clean_email, clean_phone, now_iso()),
            conflict=f"insurer {clean_name} already exists",
        )
        audit_now(store, actor, "create", "insurer", insurer_id, clean_name)
    return get_insurer(store, insurer_id)


_INSURER_SELECT = "SELECT id, name, email, phone, active, created_at FROM insurers"

get_insurer = result_getter(_INSURER_SELECT, "", "insurer", insurer_from_row)


def list_insurers(store: Store, *, include_inactive: bool = False) -> list[Insurer]:
    return fetch_results(
        store,
        _INSURER_SELECT + " WHERE (? = 1 OR active = 1) ORDER BY name, id",
        (1 if include_inactive else 0,),
        convert=insurer_from_row,
    )


def deactivate_insurer(store: Store, *, actor: str, insurer_id: int) -> Insurer:
    with mutation(store, actor) as actor:
        insurer = get_insurer(store, insurer_id)
        if not insurer["active"]:
            raise InvalidStateError(f"insurer {insurer_id} is already inactive")
        open_claims = store.connection.execute(
            "SELECT COUNT(*) FROM claims c JOIN policies p ON p.id = c.policy_id"
            " WHERE p.insurer_id = ? AND c.status IN"
            " ('submitted', 'under_review', 'approved', 'partially_approved')",
            (insurer_id,),
        ).fetchone()[0]
        if int(open_claims):
            raise InvalidStateError(f"insurer {insurer_id} still has {open_claims} open claim(s)")
        store.connection.execute("UPDATE insurers SET active = 0 WHERE id = ?", (insurer_id,))
        audit_now(store, actor, "deactivate", "insurer", insurer_id, "")
    return get_insurer(store, insurer_id)


def create_policy(
    store: Store,
    *,
    actor: str,
    insurer_id: int,
    animal_id: int,
    policy_number: str,
    coverage_percent: int,
    annual_limit: str,
    deductible: str = "0",
    excess: str = "0",
    copay_percent: int = 0,
    starts_on: str,
    ends_on: str,
    exclusion_codes: tuple[str, ...] = (),
    exclusion_texts: tuple[str, ...] = (),
) -> PolicyDetail:
    with mutation(store, actor) as actor:
        clean_number = require_text(policy_number, field="policy number", max_length=64)
        if not 1 <= coverage_percent <= 100:
            raise ValidationError("coverage percent must be between 1 and 100")
        if not 0 <= copay_percent <= 99:
            raise ValidationError("co-pay percent must be between 0 and 99")
        limit_cents = parse_cents(annual_limit, field="annual limit")
        if limit_cents <= 0:
            raise ValidationError("annual limit must be positive")
        deductible_cents = require_non_negative(
            parse_cents(deductible, field="deductible"), field="deductible"
        )
        excess_cents = require_non_negative(parse_cents(excess, field="excess"), field="excess")
        start = parse_date(starts_on, field="starts on")
        end = parse_date(ends_on, field="ends on")
        if end < start:
            raise ValidationError("policy ends on must not be before it starts")
        exclusions = [("diagnosis_code", code) for code in exclusion_codes] + [
            ("text", text) for text in exclusion_texts
        ]
        cleaned = [(_clean_exclusion(kind, pattern), kind) for kind, pattern in exclusions]
        insurer = get_insurer(store, insurer_id)
        if not insurer["active"]:
            raise InvalidStateError(f"insurer {insurer_id} is inactive")
        get_animal(store, animal_id)
        policy_id = insert_or_conflict(
            store,
            "INSERT INTO policies (insurer_id, animal_id, policy_number, coverage_percent,"
            " annual_limit_cents, deductible_cents, excess_cents, copay_percent,"
            " starts_on, ends_on, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                insurer_id,
                animal_id,
                clean_number,
                coverage_percent,
                limit_cents,
                deductible_cents,
                excess_cents,
                copay_percent,
                start.isoformat(),
                end.isoformat(),
                actor,
                now_iso(),
            ),
            conflict=f"insurer {insurer_id} already has policy number {clean_number}",
        )
        for pattern, kind in cleaned:
            _insert_exclusion(store, policy_id, kind, pattern)
        audit_now(store, actor, "create", "policy", policy_id, clean_number)
    return policy_detail(store, policy_id)


def _clean_exclusion(kind: str, pattern: str) -> str:
    require_choice(kind, EXCLUSION_KINDS, field="exclusion kind")
    cleaned = require_text(pattern, field="exclusion pattern", max_length=200)
    # Diagnosis codes compare exactly, so store them upper-cased like
    # clinical codes; text patterns match case-insensitively as typed.
    return cleaned.upper() if kind == "diagnosis_code" else cleaned


def _insert_exclusion(store: Store, policy_id: int, kind: str, pattern: str) -> int:
    return insert_or_conflict(
        store,
        "INSERT INTO policy_exclusions (policy_id, kind, pattern, created_at)"
        " VALUES (?, ?, ?, ?)",
        (policy_id, kind, pattern, now_iso()),
        conflict=f"policy {policy_id} already excludes {pattern!r}",
    )


def add_exclusion(
    store: Store, *, actor: str, policy_id: int, kind: str, pattern: str
) -> ExclusionAdded:
    with mutation(store, actor) as actor:
        cleaned = _clean_exclusion(kind, pattern)
        policy = get_policy(store, policy_id)
        if policy["status"] == "cancelled":
            raise InvalidStateError(f"policy {policy_id} is cancelled and cannot change")
        exclusion_id = _insert_exclusion(store, policy_id, kind, cleaned)
        audit_now(store, actor, "add_exclusion", "policy", policy_id, cleaned)
    return {"id": exclusion_id, "policy_id": policy_id, "kind": kind, "pattern": cleaned}


get_policy = result_getter(_POLICY_SELECT, "p", "policy", policy_from_row)


def list_policies(
    store: Store,
    *,
    animal_id: int | None = None,
    insurer_id: int | None = None,
    status: str | None = None,
    limit: int = 200,
) -> list[Policy]:
    require_choice(status, POLICY_STATUSES, field="status")
    return fetch_filtered(
        store,
        _POLICY_SELECT,
        {
            "animal_id": ("p.animal_id = :animal_id", animal_id),
            "insurer_id": ("p.insurer_id = :insurer_id", insurer_id),
            "status": ("p.status = :status", status),
        },
        order="p.ends_on, p.id",
        convert=policy_from_row,
        limit=limit,
    )


def policy_detail(store: Store, policy_id: int) -> PolicyDetail:
    policy = get_policy(store, policy_id)
    exclusions = fetch_results(
        store,
        "SELECT id, policy_id, kind, pattern, created_at FROM policy_exclusions"
        " WHERE policy_id = ? ORDER BY kind, pattern, id",
        (policy_id,),
        convert=exclusion_from_row,
    )
    usage = fetch_result(
        store,
        "SELECT COUNT(*) AS claims,"
        " COALESCE(SUM(CASE WHEN status IN ('submitted', 'under_review')"
        "   THEN eligible_cents WHEN approved_cents IS NOT NULL"
        "   THEN approved_cents ELSE 0 END), 0) AS committed_cents,"
        " COALESCE(SUM(deductible_applied_cents), 0) AS deductible_applied_cents"
        " FROM claims WHERE policy_id = ? AND status NOT IN ('draft', 'denied')"
        " AND NOT (status = 'closed' AND approved_cents IS NULL)",
        (policy_id,),
        missing=f"policy {policy_id} does not exist",
        convert=usage_from_row,
    )
    return {"policy": policy, "exclusions": exclusions, "usage": usage}


def set_policy_status(
    store: Store, *, actor: str, policy_id: int, status: str, reason: str | None = None
) -> Policy:
    """Move a policy active <-> lapsed, or to cancelled (final)."""
    actor = require_actor(actor)
    require_choice(status, POLICY_STATUSES, field="status")
    clean_reason = optional_text(reason, field="status reason", max_length=500)
    if status in ("lapsed", "cancelled") and clean_reason is None:
        raise ValidationError(f"a {status} policy needs a reason")
    with store.transaction():
        policy = get_policy(store, policy_id)
        require_transition(
            {
                "active": ("lapsed", "cancelled"),
                "lapsed": ("active", "cancelled"),
                "cancelled": (),
            },
            f"policy {policy_id}",
            policy["status"],
            status,
        )
        store.connection.execute(
            "UPDATE policies SET status = ?, status_reason = ? WHERE id = ?",
            (status, clean_reason, policy_id),
        )
        audit_now(store, actor, f"policy_{status}", "policy", policy_id, clean_reason or "")
    return get_policy(store, policy_id)
