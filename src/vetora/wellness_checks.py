"""Wellness checks: one visit worked through a protocol checklist.

A check records one result per checklist item assessed. Required
items must be covered: a required item may be skipped only with
the finding saying why, and an abnormal result always needs its
finding. Optional items may be left unrecorded. A ``pass`` overall
cannot sit beside an abnormal item - that visit needs ``follow_up``
or ``refer`` - while follow-up and referral remain the
veterinarian's judgement even when every item is done. Recording a
check advances the enrolment's next due date one protocol interval
after the visit, whatever the outcome: the next screening is due
then, and any sooner follow-up is its own appointment.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from vetora.common import audit_now, fetch_result, fetch_results, insert_or_conflict, now_iso
from vetora.errors import InvalidStateError, ValidationError
from vetora.registry import require_active_veterinarian
from vetora.results_wellness import (
    ProtocolItem,
    WellnessCheck,
    WellnessCheckDetail,
    WellnessCheckItem,
    check_from_row,
    check_item_from_row,
)
from vetora.store import Store
from vetora.validation import (
    optional_text,
    parse_date,
    parse_past_or_today,
    require_actor,
    require_choice,
    require_limit,
    require_positive_id,
)
from vetora.wellness import get_protocol, list_protocol_items
from vetora.wellness_enrolments import get_enrolment

OVERALL_STATUSES = ("pass", "follow_up", "refer")
ITEM_STATUSES = ("done", "skipped", "abnormal")

CHECK_SELECT = (
    "SELECT c.id, c.enrolment_id, e.animal_id, a.name AS animal_name,"
    " p.code AS protocol_code, c.checked_on, c.checked_by,"
    " s.full_name AS checked_by_name, c.overall_status, c.notes,"
    " c.next_due_on, c.created_by, c.created_at"
    " FROM wellness_checks c"
    " JOIN wellness_enrolments e ON e.id = c.enrolment_id"
    " JOIN animals a ON a.id = e.animal_id"
    " JOIN screening_protocols p ON p.id = e.protocol_id"
    " JOIN staff s ON s.id = c.checked_by"
)
_CHECK_ITEM_SELECT = (
    "SELECT i.id, i.check_id, i.protocol_item_id, pi.kind, pi.label,"
    " pi.required, i.status, i.finding"
    " FROM wellness_check_items i"
    " JOIN protocol_items pi ON pi.id = i.protocol_item_id"
)


def _validate_items(
    protocol_items: list[ProtocolItem], items: list[dict[str, Any]]
) -> list[tuple[int, str, str | None]]:
    """Checklist coverage: required covered, findings where owed."""
    by_id = {item["id"]: item for item in protocol_items}
    seen: set[int] = set()
    cleaned: list[tuple[int, str, str | None]] = []
    for entry in items:
        item_id = entry.get("protocol_item_id")
        if not isinstance(item_id, int) or isinstance(item_id, bool):
            raise ValidationError("each check item needs a protocol item id")
        if item_id in seen:
            raise ValidationError(f"protocol item {item_id} is recorded twice")
        seen.add(item_id)
        item = by_id.get(item_id)
        if item is None:
            raise ValidationError(f"protocol item {item_id} is not on this protocol")
        status = entry.get("status")
        require_choice(status, ITEM_STATUSES, field="item status")
        finding = optional_text(entry.get("finding"), field="finding", max_length=1000)
        if status == "abnormal" and finding is None:
            raise ValidationError(f"abnormal item {item['label']} needs a finding")
        if status == "skipped" and item["required"] and finding is None:
            raise ValidationError(f"required item {item['label']} was skipped without a reason")
        cleaned.append((item_id, str(status), finding))
    missing = [item for item in protocol_items if item["required"] and item["id"] not in seen]
    if missing:
        labels = ", ".join(item["label"] for item in missing)
        raise ValidationError(f"required checklist items not recorded: {labels}")
    return cleaned


def record_check(
    store: Store,
    *,
    actor: str,
    enrolment_id: int,
    checked_by: int,
    overall_status: str,
    items: list[dict[str, Any]],
    checked_on: str | None = None,
    notes: str | None = None,
) -> WellnessCheckDetail:
    actor = require_actor(actor)
    require_choice(overall_status, OVERALL_STATUSES, field="overall status")
    checked = parse_past_or_today(checked_on, field="checked on")
    clean_notes = optional_text(notes, field="notes", max_length=2000)
    with store.transaction():
        enrolment = get_enrolment(store, enrolment_id)
        if enrolment["status"] != "active":
            raise InvalidStateError(
                f"wellness enrolment {enrolment_id} is {enrolment['status']};"
                " only an active enrolment can be checked"
            )
        if checked < parse_date(enrolment["enrolled_on"], field="enrolled on"):
            raise ValidationError("checked on must not be before the enrolment")
        require_active_veterinarian(store, checked_by)
        protocol = get_protocol(store, enrolment["protocol_id"])
        cleaned = _validate_items(list_protocol_items(store, protocol_id=protocol["id"]), items)
        if overall_status == "pass" and any(status == "abnormal" for _, status, _ in cleaned):
            raise ValidationError(
                "a check with an abnormal item cannot pass overall;" " use follow_up or refer"
            )
        next_due = checked + timedelta(days=protocol["interval_days"])
        check_id = insert_or_conflict(
            store,
            "INSERT INTO wellness_checks (enrolment_id, checked_on, checked_by,"
            " overall_status, notes, next_due_on, created_by, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                enrolment_id,
                checked.isoformat(),
                checked_by,
                overall_status,
                clean_notes,
                next_due.isoformat(),
                actor,
                now_iso(),
            ),
            conflict=f"wellness check for enrolment {enrolment_id} already exists",
        )
        for item_id, status, finding in cleaned:
            store.connection.execute(
                "INSERT INTO wellness_check_items (check_id, protocol_item_id,"
                " status, finding) VALUES (?, ?, ?, ?)",
                (check_id, item_id, status, finding),
            )
        store.connection.execute(
            "UPDATE wellness_enrolments SET next_due_on = ? WHERE id = ?",
            (next_due.isoformat(), enrolment_id),
        )
        audit_now(store, actor, "create", "wellness_check", check_id, overall_status)
    return check_detail(store, check_id=check_id)


def get_check(store: Store, check_id: int) -> WellnessCheck:
    require_positive_id(check_id, field="wellness check id")
    return fetch_result(
        store,
        CHECK_SELECT + " WHERE c.id = ?",
        (check_id,),
        missing=f"wellness check {check_id} does not exist",
        convert=check_from_row,
    )


def list_checks(store: Store, *, enrolment_id: int, limit: int = 200) -> list[WellnessCheck]:
    require_limit(limit)
    get_enrolment(store, enrolment_id)
    return fetch_results(
        store,
        CHECK_SELECT + " WHERE c.enrolment_id = ?" " ORDER BY c.checked_on DESC, c.id DESC LIMIT ?",
        (enrolment_id, limit),
        convert=check_from_row,
    )


def list_check_items(store: Store, *, check_id: int) -> list[WellnessCheckItem]:
    get_check(store, check_id)
    return fetch_results(
        store,
        _CHECK_ITEM_SELECT + " WHERE i.check_id = ? ORDER BY i.id",
        (check_id,),
        convert=check_item_from_row,
    )


def check_detail(store: Store, *, check_id: int) -> WellnessCheckDetail:
    return {
        "check": get_check(store, check_id),
        "items": list_check_items(store, check_id=check_id),
    }
