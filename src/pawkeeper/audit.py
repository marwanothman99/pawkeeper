"""Read-only queries over the audit log every mutation writes to."""

from __future__ import annotations

from pawkeeper.common import fetch_filtered
from pawkeeper.errors import ValidationError
from pawkeeper.results_operations import AuditEntry, audit_entry_from_row
from pawkeeper.store import Store
from pawkeeper.validation import format_instant, parse_instant


def list_audit_log(
    store: Store,
    *,
    actor: str | None = None,
    entity: str | None = None,
    entity_id: int | None = None,
    action: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = 200,
) -> list[AuditEntry]:
    """Audit entries newest first, filtered by any combination given."""
    since_stamp = format_instant(parse_instant(since, field="since")) if since else None
    until_stamp = format_instant(parse_instant(until, field="until")) if until else None
    if since_stamp and until_stamp and until_stamp < since_stamp:
        raise ValidationError("until must not be before since")
    return fetch_filtered(
        store,
        "SELECT id, actor, action, entity, entity_id, detail, created_at FROM audit_log",
        {
            "actor": ("actor = :actor", actor),
            "entity": ("entity = :entity", entity),
            "entity_id": ("entity_id = :entity_id", entity_id),
            "action": ("action = :action", action),
            "since": ("created_at >= :since", since_stamp),
            "until": ("created_at < :until", until_stamp),
        },
        order="id DESC",
        convert=audit_entry_from_row,
        limit=limit,
    )
