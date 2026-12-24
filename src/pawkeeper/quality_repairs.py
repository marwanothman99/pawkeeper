"""Safe data-quality repairs: explicit, dry-run by default, audited.

Only three checks are repairable, each a status transition the
domain already allows and no reasonable workflow would dispute:
lapsing a policy past its end date, cancelling a reminder that was
due and never sent, expiring a waitlist entry whose window closed.
Anything judgement-shaped (a stale booked appointment might be a
no-show or a diary error) is reported, never auto-mutated.

A repair run re-derives its candidates inside the write transaction
when applying, so the rows changed are exactly the rows still
matching the check under the lock; every changed row gets its own
audit entry naming the actor and the check.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pawkeeper.branches import branch_filter_id
from pawkeeper.common import (
    audit_now,
)
from pawkeeper.errors import ValidationError
from pawkeeper.quality import check_spec
from pawkeeper.quality_types import QualityContext
from pawkeeper.store import Store
from pawkeeper.validation import format_instant, parse_instant, require_actor

# check code -> (candidate SQL, update SQL, audit entity, audit action)
# Candidate SQL binds the same QualityContext params as the check it
# repairs and returns id plus a human detail for the dry-run listing.
_REPAIRS: dict[str, tuple[str, str, str, str]] = {
    "policy_active_past_end": (
        "SELECT id, 'policy ' || policy_number || ' ended ' || ends_on AS detail"
        " FROM policies WHERE status = 'active' AND ends_on < :today"
        " AND :branch_id IS NULL ORDER BY id",
        "UPDATE policies SET status = 'lapsed',"
        " status_reason = 'quality repair: policy past its end date'"
        " WHERE id = ? AND status = 'active'",
        "policy",
        "quality_repair_lapse",
    ),
    "reminder_overdue_unsent": (
        "SELECT id, kind || ' reminder due ' || due_at AS detail FROM reminders"
        " WHERE status = 'pending' AND due_at < :now AND :branch_id IS NULL"
        " ORDER BY id",
        "UPDATE reminders SET status = 'cancelled',"
        " last_error = 'quality repair: overdue and unsent'"
        " WHERE id = ? AND status = 'pending'",
        "reminder",
        "quality_repair_expire",
    ),
    "waitlist_waiting_past_window": (
        "SELECT w.id AS id, 'window closed ' || w.latest_at AS detail"
        " FROM waitlist_entries w LEFT JOIN rooms r ON r.id = w.room_id"
        " WHERE w.status = 'waiting' AND w.latest_at < :now"
        " AND (:branch_id IS NULL OR r.branch_id = :branch_id) ORDER BY w.id",
        "UPDATE waitlist_entries SET status = 'expired'" " WHERE id = ? AND status = 'waiting'",
        "waitlist_entry",
        "quality_repair_expire",
    ),
}

REPAIRABLE_CODES = tuple(sorted(_REPAIRS))


def repair_quality(
    store: Store,
    *,
    actor: str,
    check: str,
    apply: bool = False,
    as_of: str | None = None,
    branch: str | int | None = None,
) -> dict[str, Any]:
    """List (dry-run) or apply the safe repair for one check.

    Dry-run is the default and mutates nothing. ``apply`` requires a
    non-blank actor (audited per row) and re-checks candidates inside
    the transaction. A branch filter is refused for checks whose
    findings no branch owns, rather than silently ignored.
    """
    spec = check_spec(check)
    if check not in _REPAIRS:
        raise ValidationError(
            f"check {check!r} has no safe automatic repair;"
            f" repairable checks: {', '.join(REPAIRABLE_CODES)}"
        )
    if branch is not None and not spec.branch_scoped:
        raise ValidationError(f"check {check!r} is not branch-scoped; --branch does not apply")
    clean_actor = require_actor(actor) if apply else actor.strip()
    moment = parse_instant(as_of, field="as of") if as_of else datetime.now(timezone.utc)
    context = QualityContext(as_of=moment, branch_id=branch_filter_id(store, branch))
    candidate_sql, update_sql, entity, action = _REPAIRS[check]
    params = context.params()

    def candidates() -> list[dict[str, Any]]:
        return [
            {"entity": entity, "entity_id": int(row["id"]), "detail": str(row["detail"])}
            for row in store.connection.execute(candidate_sql, params).fetchall()
        ]

    if not apply:
        found = candidates()
        return {
            "check": check,
            "as_of": format_instant(moment),
            "dry_run": True,
            "candidates": found,
            "candidate_count": len(found),
            "repaired": 0,
        }
    with store.transaction():
        found = candidates()
        for candidate in found:
            cursor = store.connection.execute(update_sql, (candidate["entity_id"],))
            if cursor.rowcount != 1:  # pragma: no cover - re-checked under the lock
                raise ValidationError(
                    f"{entity} {candidate['entity_id']} changed during repair; rolled back"
                )
            audit_now(
                store,
                clean_actor,
                action,
                entity,
                int(candidate["entity_id"]),
                f"{check}: {candidate['detail']}",
            )
    return {
        "check": check,
        "as_of": format_instant(moment),
        "dry_run": False,
        "candidates": found,
        "candidate_count": len(found),
        "repaired": len(found),
    }
