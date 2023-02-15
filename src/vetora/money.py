"""Money is integer USD cents everywhere; parsing is exact or refused.

Fractional cents, thousands separators, currency symbols and scientific
notation are rejected rather than rounded, because silently correcting a
price is how billing disputes start.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from vetora.errors import ValidationError

_AMOUNT = re.compile(r"^-?\d+(\.\d{1,2})?$")


def parse_cents(text: str, *, field: str = "amount") -> int:
    """Parse a decimal string such as ``12.30`` into ``1230`` cents."""
    cleaned = text.strip()
    if not _AMOUNT.match(cleaned):
        raise ValidationError(
            f"{field} must be a plain decimal with at most two places, got {text!r}"
        )
    try:
        value = Decimal(cleaned)
    except InvalidOperation as exc:  # pragma: no cover - regex already gates this
        raise ValidationError(f"{field} is not a valid amount: {text!r}") from exc
    cents = value * 100
    if cents != cents.to_integral_value():
        raise ValidationError(f"{field} has fractional cents: {text!r}")
    return int(cents)


def format_cents(cents: int) -> str:
    """Render integer cents as a signed decimal string, e.g. ``-4.05``."""
    sign = "-" if cents < 0 else ""
    whole, fraction = divmod(abs(cents), 100)
    return f"{sign}{whole}.{fraction:02d}"


def require_non_negative(cents: int, *, field: str) -> int:
    if cents < 0:
        raise ValidationError(f"{field} must not be negative, got {format_cents(cents)}")
    return cents


def split_cents(total: int, weights: list[int]) -> list[int]:
    """Split ``total`` cents across positive ``weights`` with no cent lost.

    Largest-remainder allocation: every share is the floor of its exact
    proportion, then leftover cents go to the largest fractional parts,
    ties broken by position so the result is deterministic.
    """
    if not weights:
        raise ValidationError("cannot split an amount across zero shares")
    if any(weight <= 0 for weight in weights):
        raise ValidationError("split weights must all be positive")
    weight_sum = sum(weights)
    exact = [total * weight for weight in weights]
    shares = [value // weight_sum for value in exact]
    leftover = total - sum(shares)
    order = sorted(
        range(len(weights)),
        key=lambda index: (-(exact[index] % weight_sum), index),
    )
    step = 1 if leftover >= 0 else -1
    for index in order[: abs(leftover)]:
        shares[index] += step
    return shares
