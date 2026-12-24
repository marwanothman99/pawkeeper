"""Input validation shared by the domain layer.

Every helper either returns a cleaned value or raises ``ValidationError``.
Nothing is clamped, defaulted or skipped silently.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import overload

from pawkeeper.errors import ValidationError

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE = re.compile(r"^\+?[0-9][0-9 ()-]{5,19}$")


def require_text(value: str, *, field: str, max_length: int = 200) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValidationError(f"{field} must not be blank")
    if len(cleaned) > max_length:
        raise ValidationError(f"{field} must be at most {max_length} characters")
    if any(ord(char) < 32 for char in cleaned):
        raise ValidationError(f"{field} must not contain control characters")
    return cleaned


def optional_text(value: str | None, *, field: str, max_length: int = 500) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_length:
        raise ValidationError(f"{field} must be at most {max_length} characters")
    return cleaned


@overload
def require_choice(
    value: str,
    allowed: tuple[str, ...],
    *,
    field: str,
    include_value: bool = True,
    display: str | None = None,
) -> str: ...


@overload
def require_choice(
    value: None,
    allowed: tuple[str, ...],
    *,
    field: str,
    include_value: bool = True,
    display: str | None = None,
) -> None: ...


def require_choice(
    value: str | None,
    allowed: tuple[str, ...],
    *,
    field: str,
    include_value: bool = True,
    display: str | None = None,
) -> str | None:
    """Return ``value`` if it is one of ``allowed``, else refuse it.

    ``None`` passes through so optional filters share the same guard as
    required fields. ``display`` lets a caller that validated a cleaned
    value report the raw input the user actually typed.
    """
    if value is None:
        return None
    if value not in allowed:
        choices = ", ".join(allowed)
        if include_value:
            shown = value if display is None else display
            raise ValidationError(f"{field} must be one of {choices}, got {shown!r}")
        raise ValidationError(f"{field} must be one of {choices}")
    return value


def require_email(value: str, *, field: str = "email") -> str:
    cleaned = require_text(value, field=field, max_length=254).lower()
    if not _EMAIL.match(cleaned):
        raise ValidationError(f"{field} is not a valid email address: {value!r}")
    return cleaned


def optional_phone(value: str | None, *, field: str = "phone") -> str | None:
    cleaned = optional_text(value, field=field, max_length=25)
    if cleaned is not None and not _PHONE.match(cleaned):
        raise ValidationError(f"{field} is not a valid phone number: {value!r}")
    return cleaned


def require_positive_id(value: int, *, field: str) -> int:
    if value <= 0:
        raise ValidationError(f"{field} must be a positive id, got {value}")
    return value


def require_optional_ids(**ids: int | None) -> None:
    """Every given optional id filter is positive; ``None`` is unset.

    The list-filter guard domains repeated per id column: the
    keyword names the column, and its field label is the name
    with underscores as spaces (``owner_id`` -> "owner id").
    """
    for name, value in ids.items():
        if value is not None:
            require_positive_id(value, field=name.replace("_", " "))


def require_bounded_int(value: int, *, field: str, minimum: int, maximum: int) -> int:
    """An integer inside inclusive bounds; booleans are not integers here."""
    if isinstance(value, bool) or not minimum <= value <= maximum:
        raise ValidationError(f"{field} must be between {minimum} and {maximum}")
    return value


def utc_today() -> date:
    """Today in UTC, the clinic-wide calendar for date-only fields."""
    return datetime.now(timezone.utc).date()


def require_weight_grams(value: int | None) -> int | None:
    """An optional recorded weight; when given it must be positive."""
    if value is not None and value <= 0:
        raise ValidationError("weight must be a positive number of grams")
    return value


def require_limit(value: int) -> int:
    """List limits are explicit and positive; nothing is clamped."""
    if value <= 0:
        raise ValidationError("limit must be positive")
    return value


def require_actor(value: str) -> str:
    """Mutations are audited, so an actor name is always required."""
    return require_text(value, field="actor", max_length=80)


def parse_instant(value: str, *, field: str) -> datetime:
    """Parse an ISO-8601 instant; naive values are refused, not assumed UTC."""
    text = value.strip()
    candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise ValidationError(f"{field} is not an ISO-8601 datetime: {value!r}") from exc
    if parsed.tzinfo is None:
        raise ValidationError(f"{field} must carry a timezone offset: {value!r}")
    return parsed.astimezone(timezone.utc)


def format_instant(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def instant_or_now(value: str | None, *, field: str) -> str:
    """An optional instant as stored text, defaulting to now (UTC).

    The stamp shape every lifecycle step shares: the caller may
    backdate the act, never leave it unstamped.
    """
    if value:
        return format_instant(parse_instant(value, field=field))
    return format_instant(datetime.now(timezone.utc))


def actual_instant(value: str, *, field: str) -> str:
    """An instant that has already happened, formatted for storage."""
    stamp = format_instant(parse_instant(value, field=field))
    if stamp > format_instant(datetime.now(timezone.utc)):
        raise ValidationError(f"{field} must not be in the future")
    return stamp


def past_instant_or_now(value: str | None, *, field: str) -> str:
    """An optional past instant, defaulting to now, in one guard.

    The instant-or-now then refuse-the-future pair every recorded
    act shares - admission, observation, triage, charting - so no
    module hand-rolls the two-step check or drifts on the message.
    """
    return actual_instant(value, field=field) if value else instant_or_now(None, field=field)


# Physiological bounds for recorded vitals, shared by surgery
# observations and ward observation charts so a heart rate means the
# same range wherever it is charted. ``heart_rate`` is the ward
# chart's name for the surgery timeline's ``heart_rate_bpm``.
VITAL_RANGES: dict[str, tuple[int, int]] = {
    "heart_rate_bpm": (10, 300),
    "heart_rate": (10, 300),
    "respiratory_rate": (2, 120),
    "spo2_percent": (50, 100),
    "systolic_bp": (40, 300),
    "diastolic_bp": (20, 200),
    "pain_score": (0, 10),
}


def require_vitals(**values: int | None) -> None:
    """Range-check each recorded vital; unrecorded ones pass."""
    for field, value in values.items():
        if value is None:
            continue
        low, high = VITAL_RANGES[field]
        if isinstance(value, bool) or not low <= value <= high:
            raise ValidationError(f"{field} must be between {low} and {high}, got {value}")


# The mentation scale every vitals timeline charts against - ward
# observations, triage assessments and critical-care monitoring - so
# "dull" means the same recorded state wherever it appears.
MENTATIONS = ("bright", "quiet", "dull", "stuporous", "comatose")


def require_blood_pressure(
    systolic_bp: int | None, diastolic_bp: int | None, *, pair: bool = False
) -> None:
    """Blood pressure as a pair: systolic must exceed diastolic.

    Surgery vitals may chart either side alone; critical-care
    monitoring charts the pair or neither (``pair=True``). The
    ordering rule and its wording live here once either way.
    """
    if pair and (systolic_bp is None) != (diastolic_bp is None):
        raise ValidationError("systolic and diastolic blood pressure are recorded together")
    if systolic_bp is not None and diastolic_bp is not None and systolic_bp <= diastolic_bp:
        raise ValidationError("systolic blood pressure must exceed diastolic")


def temperature_c_text(tenths: int | None) -> str | None:
    """Stored temperature tenths presented as exact degrees C text."""
    return format_decimal(Decimal(tenths) / 10) if tenths else None


def parse_temperature_tenths(value: str) -> int:
    """A temperature in degrees C as exact tenths, range-checked."""
    degrees = parse_decimal(value, field="temperature c", max_places=1)
    tenths = int(degrees * 10)
    if not 300 <= tenths <= 450:
        raise ValidationError(f"temperature c must be between 30.0 and 45.0, got {value}")
    return tenths


_SIGNED_TENTHS = re.compile(r"^-?\d+(\.\d)?$")


def parse_signed_tenths(value: str, *, field: str) -> int:
    """A signed one-decimal value as exact tenths, range-checked.

    Storage temperatures run below zero (a freezer at -18.0), so the
    unsigned physiological parser cannot serve; exponents, a second
    decimal place and values outside -100.0..100.0 are refused rather
    than rounded.
    """
    cleaned = value.strip()
    if not _SIGNED_TENTHS.match(cleaned):
        raise ValidationError(
            f"{field} must be a plain decimal with at most one place, got {value!r}"
        )
    tenths = int(Decimal(cleaned) * 10)
    if not -1000 <= tenths <= 1000:
        raise ValidationError(f"{field} must be between -100.0 and 100.0, got {value}")
    return tenths


def require_capacity_weight(
    capacity: int, max_weight_grams: int | None, *, maximum: int = 500
) -> None:
    """A place's capacity and optional weight limit, in one guard.

    Kennels, service areas and ward cages all hold up to ``capacity``
    animals and refuse animals over an optional gram limit.
    """
    require_bounded_int(capacity, field="capacity", minimum=1, maximum=maximum)
    if max_weight_grams is not None and max_weight_grams <= 0:
        raise ValidationError("max weight must be a positive number of grams")


def escape_like(value: str) -> str:
    """Escape LIKE wildcards so user search text matches literally."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def parse_date(value: str, *, field: str) -> date:
    """Parse a strict ISO calendar date; datetimes are refused."""
    cleaned = require_text(value, field=field, max_length=10)
    try:
        parsed = date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValidationError(f"{field} is not an ISO date: {value!r}") from exc
    if parsed.isoformat() != cleaned:
        raise ValidationError(f"{field} is not an ISO date: {value!r}")
    return parsed


def parse_as_of(value: str | None, *, limit: int | None = None) -> date:
    """An optional report date; today (UTC) when not given.

    Due/overdue lists pass their ``limit`` so the pair every such
    list validated - a positive limit and a real as-of date - is
    checked in one place with one message each.
    """
    if limit is not None:
        require_limit(limit)
    return parse_date(value, field="as of") if value else utc_today()


def parse_start_review(starts_on: str, review_on: str) -> tuple[date, date]:
    """A plan's start and review dates; review never predates start.

    The pair nutrition and training plans both carry, validated
    once so the two plan kinds cannot drift on the rule or wording.
    """
    starts = parse_date(starts_on, field="starts on")
    review = parse_date(review_on, field="review on")
    if review < starts:
        raise ValidationError("review on must not be before starts on")
    return starts, review


def require_not_future(day: date, *, field: str) -> date:
    """A calendar date that has already happened, never a future one."""
    if day > utc_today():
        raise ValidationError(f"{field} must not be in the future")
    return day


def parse_past_date(value: str, *, field: str) -> date:
    """A required date that has already happened, in one guard.

    The parse-then-refuse-future pair every clinical record date
    needs - diagnosis, examination, review, dose - so no module
    hand-rolls the two-step check or drifts on the message.
    """
    return require_not_future(parse_date(value, field=field), field=field)


def parse_past_or_today(value: str | None, *, field: str) -> date:
    """An optional past date, defaulting to today when not given.

    The status-step and completion shape: the caller may backdate
    the act, never future-date it, and omitting the date means the
    act happens today.
    """
    return parse_past_date(value, field=field) if value else utc_today()


def overdue_days(today: date, due_on: str, *, field: str) -> int:
    """Whole days ``due_on`` sits before ``today`` (0 when due today)."""
    return max(0, (today - parse_date(due_on, field=field)).days)


def utc_midnight(value: str, *, field: str = "date") -> datetime:
    """Validated calendar date as the UTC instant that starts it."""
    day = parse_date(value, field=field)
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)


def period_bounds(from_date: str, to_date: str) -> tuple[str, str, int]:
    """A validated reporting period as half-open UTC instants plus its
    length in days; at most 366 days so a typo cannot scan forever."""
    start = parse_date(from_date, field="from date")
    end = parse_date(to_date, field="to date")
    if end < start:
        raise ValidationError("to date must not be before from date")
    days = (end - start).days + 1
    if days > 366:
        raise ValidationError("reporting period must be at most 366 days")
    return (
        format_instant(datetime(start.year, start.month, start.day, tzinfo=timezone.utc)),
        format_instant(
            datetime(end.year, end.month, end.day, tzinfo=timezone.utc) + timedelta(days=1)
        ),
        days,
    )


def optional_period_bounds(
    from_date: str | None, to_date: str | None
) -> tuple[str | None, str | None]:
    """An optional reporting period: both dates or neither.

    ``(None, None)`` means unscoped, for the ``(:start IS NULL OR
    ...)`` filter shape period summaries share.
    """
    if (from_date is None) != (to_date is None):
        raise ValidationError("give both --from and --to, or neither")
    if from_date is None or to_date is None:
        return None, None
    start, end, _days = period_bounds(from_date, to_date)
    return start, end


_DECIMAL = re.compile(r"^\d+(\.\d+)?$")


def parse_decimal(value: str, *, field: str, max_places: int = 6) -> Decimal:
    """Parse a plain positive decimal exactly; exponents are refused.

    Dose arithmetic must be exact, so the text is gated to digits with
    an optional fraction and handed to ``Decimal`` untouched - never
    through a float.
    """
    cleaned = value.strip()
    if not _DECIMAL.match(cleaned):
        raise ValidationError(f"{field} must be a plain decimal, got {value!r}")
    if "." in cleaned and len(cleaned.split(".")[1]) > max_places:
        raise ValidationError(f"{field} allows at most {max_places} decimal places")
    result = Decimal(cleaned)
    if result <= 0:
        raise ValidationError(f"{field} must be positive, got {value!r}")
    return result


def format_decimal(value: Decimal) -> str:
    """Exact decimal text without exponent or trailing-zero noise."""
    return format(value.normalize(), "f")
