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

from typing import Any

from vetora.common import insert_or_conflict, now_iso, row_dict
from vetora.errors import InvalidStateError, NotFoundError, ValidationError
from vetora.money import format_cents, parse_cents, require_non_negative
from vetora.registry import get_animal
from vetora.store import Store
from vetora.validation import (
    optional_phone,
    optional_text,
    parse_date,
    require_actor,
    require_choice,
    require_email,
    require_positive_id,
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
) -> dict[str, Any]:
    actor = require_actor(actor)
    clean_name = require_text(name, field="insurer name", max_length=120)
    clean_email = require_email(email, field="insurer email") if email else None
    clean_phone = optional_phone(phone, field="insurer phone")
    with store.transaction():
        insurer_id = insert_or_conflict(
            store,
            "INSERT INTO insurers (name, email, phone, created_at) VALUES (?, ?, ?, ?)",
            (clean_name, clean_email, clean_phone, now_iso()),
            conflict=f"insurer {clean_name} already exists",
        )
        store.audit(actor, "create", "insurer", insurer_id, clean_name, now_iso())
    return get_insurer(store, insurer_id)


def get_insurer(store: Store, insurer_id: int) -> dict[str, Any]:
    require_positive_id(insurer_id, field="insurer id")
    row = store.connection.execute(
        "SELECT id, name, email, phone, active, created_at FROM insurers WHERE id = ?",
        (insurer_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"insurer {insurer_id} does not exist")
    result = row_dict(row)
    result["active"] = bool(result["active"])
    return result


def list_insurers(store: Store, *, include_inactive: bool = False) -> list[dict[str, Any]]:
    rows = store.connection.execute(
        "SELECT id, name, email, phone, active, created_at FROM insurers"
        " WHERE (? = 1 OR active = 1) ORDER BY name, id",
        (1 if include_inactive else 0,),
    ).fetchall()
    insurers = []
    for row in rows:
        item = row_dict(row)
        item["active"] = bool(item["active"])
        insurers.append(item)
    return insurers


def deactivate_insurer(store: Store, *, actor: str, insurer_id: int) -> dict[str, Any]:
    actor = require_actor(actor)
    with store.transaction():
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
        store.audit(actor, "deactivate", "insurer", insurer_id, "", now_iso())
    return get_insurer(store, insurer_id)


def _policy_money(row: dict[str, Any]) -> dict[str, Any]:
    for key in ("annual_limit_cents", "deductible_cents", "excess_cents"):
        row[key.removesuffix("_cents")] = format_cents(int(row[key]))
    return row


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
) -> dict[str, Any]:
    actor = require_actor(actor)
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
    with store.transaction():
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
        store.audit(actor, "create", "policy", policy_id, clean_number, now_iso())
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
) -> dict[str, Any]:
    actor = require_actor(actor)
    cleaned = _clean_exclusion(kind, pattern)
    with store.transaction():
        policy = get_policy(store, policy_id)
        if policy["status"] == "cancelled":
            raise InvalidStateError(f"policy {policy_id} is cancelled and cannot change")
        exclusion_id = _insert_exclusion(store, policy_id, kind, cleaned)
        store.audit(actor, "add_exclusion", "policy", policy_id, cleaned, now_iso())
    return {"id": exclusion_id, "policy_id": policy_id, "kind": kind, "pattern": cleaned}


def get_policy(store: Store, policy_id: int) -> dict[str, Any]:
    require_positive_id(policy_id, field="policy id")
    row = store.connection.execute(_POLICY_SELECT + " WHERE p.id = ?", (policy_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"policy {policy_id} does not exist")
    return _policy_money(row_dict(row))


def list_policies(
    store: Store,
    *,
    animal_id: int | None = None,
    insurer_id: int | None = None,
    status: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    require_choice(status, POLICY_STATUSES, field="status")
    if limit <= 0:
        raise ValidationError("limit must be positive")
    rows = store.connection.execute(
        _POLICY_SELECT + " WHERE (? IS NULL OR p.animal_id = ?) AND (? IS NULL OR p.insurer_id = ?)"
        " AND (? IS NULL OR p.status = ?) ORDER BY p.ends_on, p.id LIMIT ?",
        (animal_id, animal_id, insurer_id, insurer_id, status, status, limit),
    ).fetchall()
    return [_policy_money(row_dict(row)) for row in rows]


def policy_detail(store: Store, policy_id: int) -> dict[str, Any]:
    policy = get_policy(store, policy_id)
    exclusions = store.connection.execute(
        "SELECT id, policy_id, kind, pattern, created_at FROM policy_exclusions"
        " WHERE policy_id = ? ORDER BY kind, pattern, id",
        (policy_id,),
    ).fetchall()
    usage = store.connection.execute(
        "SELECT COUNT(*) AS claims,"
        " COALESCE(SUM(CASE WHEN status IN ('submitted', 'under_review')"
        "   THEN eligible_cents WHEN approved_cents IS NOT NULL"
        "   THEN approved_cents ELSE 0 END), 0) AS committed_cents,"
        " COALESCE(SUM(deductible_applied_cents), 0) AS deductible_applied_cents"
        " FROM claims WHERE policy_id = ? AND status NOT IN ('draft', 'denied')"
        " AND NOT (status = 'closed' AND approved_cents IS NULL)",
        (policy_id,),
    ).fetchone()
    return {
        "policy": policy,
        "exclusions": [row_dict(row) for row in exclusions],
        "usage": row_dict(usage),
    }


def set_policy_status(
    store: Store, *, actor: str, policy_id: int, status: str, reason: str | None = None
) -> dict[str, Any]:
    """Move a policy active <-> lapsed, or to cancelled (final)."""
    actor = require_actor(actor)
    require_choice(status, POLICY_STATUSES, field="status")
    clean_reason = optional_text(reason, field="status reason", max_length=500)
    if status in ("lapsed", "cancelled") and clean_reason is None:
        raise ValidationError(f"a {status} policy needs a reason")
    with store.transaction():
        policy = get_policy(store, policy_id)
        current = str(policy["status"])
        allowed = {
            "active": ("lapsed", "cancelled"),
            "lapsed": ("active", "cancelled"),
            "cancelled": (),
        }
        if status not in allowed[current]:
            raise InvalidStateError(f"policy {policy_id} is {current}; cannot become {status}")
        store.connection.execute(
            "UPDATE policies SET status = ?, status_reason = ? WHERE id = ?",
            (status, clean_reason, policy_id),
        )
        store.audit(actor, f"policy_{status}", "policy", policy_id, clean_reason or "", now_iso())
    return get_policy(store, policy_id)
