"""Read-only queries over the audit log every mutation writes to."""

from __future__ import annotations

from typing import Any

from vetora.common import fetch_dicts
from vetora.errors import ValidationError
from vetora.store import Store
from vetora.validation import format_instant, parse_instant, require_limit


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
) -> list[dict[str, Any]]:
    """Audit entries newest first, filtered by any combination given."""
    require_limit(limit)
    since_stamp = format_instant(parse_instant(since, field="since")) if since else None
    until_stamp = format_instant(parse_instant(until, field="until")) if until else None
    if since_stamp and until_stamp and until_stamp < since_stamp:
        raise ValidationError("until must not be before since")
    return fetch_dicts(
        store,
        "SELECT id, actor, action, entity, entity_id, detail, created_at"
        " FROM audit_log"
        " WHERE (? IS NULL OR actor = ?)"
        " AND (? IS NULL OR entity = ?)"
        " AND (? IS NULL OR entity_id = ?)"
        " AND (? IS NULL OR action = ?)"
        " AND (? IS NULL OR created_at >= ?)"
        " AND (? IS NULL OR created_at < ?)"
        " ORDER BY id DESC LIMIT ?",
        (
            actor,
            actor,
            entity,
            entity,
            entity_id,
            entity_id,
            action,
            action,
            since_stamp,
            since_stamp,
            until_stamp,
            until_stamp,
            limit,
        ),
    )
