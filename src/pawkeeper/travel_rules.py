"""Destination entry rules for travel certification.

One row per country, recorded by the operator and never seeded:
whether rabies cover is required and the wait after the dose,
whether a tapeworm treatment must fall inside a window of hours
before travel, and how many hours before travel the clinical
examination may be. Setting a rule states the whole rule, so a
revision can never leave half of an old rule beside half of a
new one.
"""

from __future__ import annotations

from pawkeeper.common import (
    audit_now,
    fetch_result,
    fetch_results,
    insert_created,
    mutating,
    now_iso,
)
from pawkeeper.errors import ValidationError
from pawkeeper.results_travel import TravelRule, travel_rule_from_row
from pawkeeper.store import Store
from pawkeeper.validation import optional_text, require_bounded_int, require_text

RULE_SELECT = (
    "SELECT id, country, rabies_required, rabies_min_days,"
    " tapeworm_required, tapeworm_window_hours, exam_window_hours,"
    " notes, created_by, created_at, updated_by, updated_at"
    " FROM certificate_requirements"
)


def clean_country(country: str) -> str:
    """A destination country as stored: trimmed, upper-case."""
    return require_text(country, field="destination country", max_length=60).upper()


def rule_for_country(store: Store, country: str) -> TravelRule | None:
    rows = fetch_results(
        store, RULE_SELECT + " WHERE country = ?", (country,), convert=travel_rule_from_row
    )
    return rows[0] if rows else None


def get_travel_rule(store: Store, *, country: str) -> TravelRule:
    """One destination rule by country; missing is a typed not-found."""
    cleaned = clean_country(country)
    return fetch_result(
        store,
        RULE_SELECT + " WHERE country = ?",
        (cleaned,),
        missing=f"no destination rule recorded for {cleaned}",
        convert=travel_rule_from_row,
    )


def list_travel_rules(store: Store) -> list[TravelRule]:
    """Every recorded destination rule, by country."""
    return fetch_results(
        store, RULE_SELECT + " ORDER BY country, id", (), convert=travel_rule_from_row
    )


@mutating
def set_travel_rule(
    store: Store,
    *,
    actor: str,
    country: str,
    rabies_required: bool = True,
    rabies_min_days: int = 21,
    tapeworm_required: bool = False,
    tapeworm_window_hours: int | None = None,
    exam_window_hours: int = 240,
    notes: str | None = None,
) -> TravelRule:
    """Record or replace one destination's entry requirements.

    The whole rule is stated each time, so an update can never
    leave half of an old rule beside half of a new one; the audit
    detail says whether the country is new or revised.
    """
    cleaned = clean_country(country)
    require_bounded_int(rabies_min_days, field="rabies min days", minimum=0, maximum=365)
    require_bounded_int(exam_window_hours, field="exam window hours", minimum=1, maximum=2160)
    if tapeworm_window_hours is not None:
        require_bounded_int(
            tapeworm_window_hours, field="tapeworm window hours", minimum=1, maximum=720
        )
    if not rabies_required and rabies_min_days:
        raise ValidationError("rabies min days must be 0 when rabies is not required")
    if tapeworm_required != (tapeworm_window_hours is not None):
        raise ValidationError(
            "tapeworm window hours is required exactly when tapeworm treatment is required"
        )
    clean_notes = optional_text(notes, field="notes")
    existing = rule_for_country(store, cleaned)
    stamp = now_iso()
    values = (
        1 if rabies_required else 0,
        rabies_min_days,
        1 if tapeworm_required else 0,
        tapeworm_window_hours,
        exam_window_hours,
        clean_notes,
    )
    if existing is None:
        rule_id = insert_created(
            store,
            "INSERT INTO certificate_requirements (country, rabies_required,"
            " rabies_min_days, tapeworm_required, tapeworm_window_hours,"
            " exam_window_hours, notes, created_by, created_at, updated_by,"
            " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (cleaned, *values, actor, stamp, actor, stamp),
            actor=actor,
            entity="certificate_requirement",
            detail=cleaned,
        )
    else:
        rule_id = existing["id"]
        store.connection.execute(
            "UPDATE certificate_requirements SET rabies_required = ?,"
            " rabies_min_days = ?, tapeworm_required = ?,"
            " tapeworm_window_hours = ?, exam_window_hours = ?, notes = ?,"
            " updated_by = ?, updated_at = ? WHERE id = ?",
            (*values, actor, stamp, rule_id),
        )
        audit_now(store, actor, "update", "certificate_requirement", rule_id, cleaned)
    return get_travel_rule(store, country=cleaned)
