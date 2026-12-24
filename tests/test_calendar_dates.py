"""Month arithmetic: clamping, anchor fidelity and anniversary years."""

from __future__ import annotations

from datetime import date

from pawkeeper.calendar_dates import add_months, anniversary_window


def test_add_months_clamps_to_short_months() -> None:
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert add_months(date(2024, 1, 31), 1) == date(2024, 2, 29)
    assert add_months(date(2026, 3, 31), -1) == date(2026, 2, 28)


def test_add_months_from_anchor_does_not_drift() -> None:
    anchor = date(2026, 1, 31)
    schedule = [add_months(anchor, months) for months in range(5)]
    assert schedule == [
        date(2026, 1, 31),
        date(2026, 2, 28),
        date(2026, 3, 31),
        date(2026, 4, 30),
        date(2026, 5, 31),
    ]


def test_add_months_crosses_years_both_ways() -> None:
    assert add_months(date(2026, 12, 15), 2) == date(2027, 2, 15)
    assert add_months(date(2026, 1, 15), -2) == date(2025, 11, 15)
    assert add_months(date(2026, 6, 15), 0) == date(2026, 6, 15)


def test_anniversary_window_contains_the_date() -> None:
    anchor = date(2025, 3, 15)
    assert anniversary_window(anchor, date(2026, 3, 14)) == (
        date(2025, 3, 15),
        date(2026, 3, 15),
    )
    assert anniversary_window(anchor, date(2026, 3, 15)) == (
        date(2026, 3, 15),
        date(2027, 3, 15),
    )
    # A leap-day anchor clamps its anniversary in common years.
    assert anniversary_window(date(2024, 2, 29), date(2025, 2, 28)) == (
        date(2025, 2, 28),
        date(2026, 2, 28),
    )
