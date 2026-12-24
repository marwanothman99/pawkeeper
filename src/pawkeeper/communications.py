"""Owner communication preferences and quiet hours.

Preferences are one row per owner, written only when stated; an owner
with no row reads as the defaults (email, English, marketing off,
appointment and lab messages on, no quiet hours) with ``is_default``
set, so absence is never mistaken for a stated choice. A preferred
channel of ``none`` blocks every outbound purpose except billing
(enforced in ``pawkeeper.communication_consent``). Quiet hours are a
UTC ``HH:MM`` window, overnight allowed, half-open at the end; they
defer rather than block. Consent and the contact decision live in
``pawkeeper.communication_consent``; the log in ``communication_log``.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, cast

from pawkeeper.common import bool_fields, fetch_dicts, now_iso
from pawkeeper.errors import ValidationError
from pawkeeper.registry import get_owner
from pawkeeper.results_communications import OwnerPreferences
from pawkeeper.store import Store
from pawkeeper.validation import require_actor, require_choice

CHANNELS = ("email", "sms", "phone", "post")
PREFERRED_CHANNELS = (*CHANNELS, "none")
PURPOSES = ("marketing", "appointment", "lab", "billing")
DEFAULT_PREFERENCES: dict[str, Any] = {
    "preferred_channel": "email",
    "language": "en",
    "marketing_opt_in": False,
    "appointment_reminders": True,
    "lab_notifications": True,
    "quiet_hours_start": None,
    "quiet_hours_end": None,
}
_BOOL_FIELDS = ("marketing_opt_in", "appointment_reminders", "lab_notifications")
_LANGUAGE = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$")
_QUIET = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
_PREFERENCE_SELECT = (
    "SELECT owner_id, preferred_channel, language, marketing_opt_in,"
    " appointment_reminders, lab_notifications, quiet_hours_start,"
    " quiet_hours_end, updated_by, updated_at FROM owner_preferences"
)


def get_owner_preferences(store: Store, owner_id: int) -> OwnerPreferences:
    owner = get_owner(store, owner_id)
    rows = fetch_dicts(store, _PREFERENCE_SELECT + " WHERE owner_id = ?", (owner_id,))
    if not rows:
        return cast(
            OwnerPreferences,
            {
                "owner_id": owner_id,
                "owner_name": owner["full_name"],
                **DEFAULT_PREFERENCES,
                "updated_by": None,
                "updated_at": None,
                "is_default": True,
            },
        )
    return cast(
        OwnerPreferences,
        {
            **bool_fields(rows[0], *_BOOL_FIELDS),
            "owner_name": owner["full_name"],
            "is_default": False,
        },
    )


def _quiet_minutes(value: str, *, field: str) -> int:
    if not _QUIET.match(value):
        raise ValidationError(f"{field} must be HH:MM (00:00-23:59), got {value!r}")
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def _merged_quiet(
    current: OwnerPreferences, start: str | None, end: str | None, clear: bool
) -> tuple[str | None, str | None]:
    if clear:
        if start is not None or end is not None:
            raise ValidationError("clear quiet hours or set them, not both")
        return None, None
    merged = (start or current["quiet_hours_start"], end or current["quiet_hours_end"])
    if (merged[0] is None) != (merged[1] is None):
        raise ValidationError("quiet hours need both a start and an end")
    if merged[0] is not None and merged[1] is not None:
        starts = _quiet_minutes(merged[0], field="quiet hours start")
        ends = _quiet_minutes(merged[1], field="quiet hours end")
        if starts == ends:
            raise ValidationError("quiet hours start and end must differ")
    return merged


def set_owner_preferences(
    store: Store,
    *,
    actor: str,
    owner_id: int,
    preferred_channel: str | None = None,
    language: str | None = None,
    marketing_opt_in: bool | None = None,
    appointment_reminders: bool | None = None,
    lab_notifications: bool | None = None,
    quiet_hours_start: str | None = None,
    quiet_hours_end: str | None = None,
    clear_quiet_hours: bool = False,
) -> OwnerPreferences:
    """Merge the stated fields over the current (or default) row."""
    actor = require_actor(actor)
    require_choice(preferred_channel, PREFERRED_CHANNELS, field="preferred channel")
    if language is not None and not _LANGUAGE.match(language.strip()):
        raise ValidationError(f"language must be a tag like 'en' or 'en-GB', got {language!r}")
    toggles = {
        "marketing_opt_in": marketing_opt_in,
        "appointment_reminders": appointment_reminders,
        "lab_notifications": lab_notifications,
    }
    for field, value in toggles.items():
        if value is not None and not isinstance(value, bool):
            raise ValidationError(f"{field} must be true or false")
    with store.transaction():
        current = get_owner_preferences(store, owner_id)
        quiet = _merged_quiet(current, quiet_hours_start, quiet_hours_end, clear_quiet_hours)
        merged: dict[str, Any] = {
            **{field: cast(dict[str, Any], current)[field] for field in DEFAULT_PREFERENCES},
            **{k: v for k, v in toggles.items() if v is not None},
            "quiet_hours_start": quiet[0],
            "quiet_hours_end": quiet[1],
        }
        if preferred_channel is not None:
            merged["preferred_channel"] = preferred_channel
        if language is not None:
            merged["language"] = language.strip()
        stamp = now_iso()
        store.connection.execute(
            "INSERT INTO owner_preferences (owner_id, preferred_channel, language,"
            " marketing_opt_in, appointment_reminders, lab_notifications,"
            " quiet_hours_start, quiet_hours_end, updated_by, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(owner_id) DO UPDATE SET"
            " preferred_channel = excluded.preferred_channel,"
            " language = excluded.language,"
            " marketing_opt_in = excluded.marketing_opt_in,"
            " appointment_reminders = excluded.appointment_reminders,"
            " lab_notifications = excluded.lab_notifications,"
            " quiet_hours_start = excluded.quiet_hours_start,"
            " quiet_hours_end = excluded.quiet_hours_end,"
            " updated_by = excluded.updated_by, updated_at = excluded.updated_at",
            (
                owner_id,
                merged["preferred_channel"],
                merged["language"],
                int(merged["marketing_opt_in"]),
                int(merged["appointment_reminders"]),
                int(merged["lab_notifications"]),
                merged["quiet_hours_start"],
                merged["quiet_hours_end"],
                actor,
                stamp,
            ),
        )
        store.audit(
            actor, "set", "owner_preferences", owner_id, str(merged["preferred_channel"]), stamp
        )
    return get_owner_preferences(store, owner_id)


def _quiet_window(preferences: OwnerPreferences) -> tuple[int, int] | None:
    start, end = preferences["quiet_hours_start"], preferences["quiet_hours_end"]
    if start is None or end is None:
        return None
    return (
        _quiet_minutes(start, field="quiet hours start"),
        _quiet_minutes(end, field="quiet hours end"),
    )


def in_quiet_hours(preferences: OwnerPreferences, moment: datetime) -> bool:
    """Half-open UTC window; start after end means it runs overnight."""
    window = _quiet_window(preferences)
    if window is None:
        return False
    start, end = window
    minute = moment.hour * 60 + moment.minute
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end


def quiet_hours_end(preferences: OwnerPreferences, moment: datetime) -> datetime | None:
    window = _quiet_window(preferences)
    if window is None or not in_quiet_hours(preferences, moment):
        return None
    start, end = window
    midnight = moment.replace(hour=0, minute=0, second=0, microsecond=0)
    ends = midnight + timedelta(minutes=end)
    if start > end and moment.hour * 60 + moment.minute >= start:
        ends += timedelta(days=1)
    return ends
