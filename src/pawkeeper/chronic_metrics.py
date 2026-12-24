"""Monitoring metrics: units, plausible bounds, milli-unit values.

Every measured value is an integer count of milli-units (value x
1000), so comparisons are exact. Each metric has the units it may
be recorded in - glucose in mg/dL or mmol/L, never silently mixed -
and a plausible ceiling: a value past it is a misplaced decimal,
not a clinical reading. ``other`` takes any short unit.
"""

from __future__ import annotations

from pawkeeper.errors import ValidationError
from pawkeeper.validation import require_bounded_int, require_choice, require_text

METRICS = (
    "glucose",
    "fructosamine",
    "creatinine",
    "sdma",
    "t4",
    "weight",
    "seizure_count",
    "pain_score",
    "other",
)
# Units each metric may be recorded in; "other" takes any short unit.
METRIC_UNITS: dict[str, tuple[str, ...]] = {
    "glucose": ("mg/dL", "mmol/L"),
    "fructosamine": ("umol/L",),
    "creatinine": ("mg/dL", "umol/L"),
    "sdma": ("ug/dL",),
    "t4": ("ug/dL", "nmol/L"),
    "weight": ("kg", "g"),
    "seizure_count": ("count",),
    "pain_score": ("score",),
    "other": (),
}
# Plausible ceilings in milli-units; a reading or bound past these is
# a data-entry error (a misplaced decimal), not a clinical value.
METRIC_MAX_MILLI: dict[str, int] = {
    "glucose": 2_000_000,
    "fructosamine": 2_000_000,
    "creatinine": 500_000,
    "sdma": 1_000_000,
    "t4": 500_000,
    "weight": 500_000,
    "seizure_count": 1_000_000,
    "pain_score": 10_000,
    "other": 10_000_000,
}
# Metrics whose true value can be zero; the rest must be positive.
ZERO_METRICS = ("seizure_count", "pain_score", "other")


def require_metric_unit(metric: str, unit: str | None) -> str:
    """The unit a metric is recorded in, from its allowlist."""
    require_choice(metric, METRICS, field="metric")
    cleaned = require_text(unit or "", field="unit", max_length=16)
    allowed = METRIC_UNITS[metric]
    if allowed and cleaned not in allowed:
        raise ValidationError(
            f"unit for {metric} must be one of {', '.join(allowed)}, got {cleaned!r}"
        )
    return cleaned


def require_value_milli(metric: str, value_milli: int, *, field: str = "value milli") -> int:
    """A milli-unit value inside its metric's plausible bounds."""
    minimum = 0 if metric in ZERO_METRICS else 1
    return require_bounded_int(
        value_milli, field=field, minimum=minimum, maximum=METRIC_MAX_MILLI[metric]
    )
