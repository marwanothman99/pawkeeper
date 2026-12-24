"""Money is integer USD cents everywhere; parsing is exact or refused.

Fractional cents, thousands separators, currency symbols and scientific
notation are rejected rather than rounded, because silently correcting a
price is how billing disputes start.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

from pawkeeper.errors import ValidationError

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


def add_formatted_cents(row: dict[str, Any], *keys: str) -> dict[str, Any]:
    """Add the human twin of each ``*_cents`` key, in exactly one place.

    Domain rows carry integer cents plus a formatted string under the
    key without the suffix; billing, insurance and claims all render
    that pair, so the derivation lives here rather than per module.
    """
    for key in keys:
        row[key.removesuffix("_cents")] = format_cents(int(row[key]))
    return row


def require_non_negative(cents: int, *, field: str) -> int:
    if cents < 0:
        raise ValidationError(f"{field} must not be negative, got {format_cents(cents)}")
    return cents


def parse_optional_fee_cents(
    value: str | None, *, field: str, maximum_cents: int = 10_000_000
) -> int | None:
    """An optional quoted fee: exact cents, non-negative, capped.

    The shape home-visit and body-care fees share; ``None`` stays
    ``None`` because no fee quoted is not a fee of zero.
    """
    if value is None:
        return None
    cents = require_non_negative(parse_cents(value, field=field), field=field)
    if cents > maximum_cents:
        raise ValidationError(f"{field} must be at most {format_cents(maximum_cents)}")
    return cents


def split_cents(total_cents: int, weights: list[int]) -> list[int]:
    """Split ``total_cents`` across ``weights`` by largest remainder.

    Each share starts at the floor of its exact proportion; the cents
    left over go one each to the largest fractional remainders, ties
    broken by earlier position, so shares always sum to the total
    exactly and the split is deterministic. Zero-weight entries get
    zero. A positive total over all-zero weights is refused rather
    than assigned arbitrarily.
    """
    if total_cents < 0:
        raise ValidationError("split total must not be negative")
    if any(weight < 0 for weight in weights):
        raise ValidationError("split weights must not be negative")
    weight_sum = sum(weights)
    if total_cents == 0:
        return [0] * len(weights)
    if weight_sum == 0:
        raise ValidationError("cannot split a positive total over zero weights")
    shares = [total_cents * weight // weight_sum for weight in weights]
    remainders = [total_cents * weight % weight_sum for weight in weights]
    leftover = total_cents - sum(shares)
    order = sorted(range(len(weights)), key=lambda index: (-remainders[index], index))
    for index in order[:leftover]:
        shares[index] += 1
    return shares
