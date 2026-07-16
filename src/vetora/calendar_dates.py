"""Calendar arithmetic shared by term- and anniversary-based rules.

Month addition clamps to the target month's last day (31 January
plus one month is 28/29 February, never 3 March), and every step is
computed from the original anchor date rather than chained, so a
monthly schedule anchored on the 31st returns to the 31st in months
that have one instead of drifting to the 28th forever. Insurance
policy years and health-plan payment schedules both depend on that
exact behaviour, so it lives here once.
"""

from __future__ import annotations

import calendar
from datetime import date


def add_months(anchor: date, months: int) -> date:
    """``anchor`` shifted by whole calendar months, day clamped."""
    total = anchor.year * 12 + (anchor.month - 1) + months
    year, month_index = divmod(total, 12)
    month = month_index + 1
    day = min(anchor.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def anniversary_window(anchor: date, on: date) -> tuple[date, date]:
    """The [start, end) anniversary year containing ``on``.

    The window is anchored on ``anchor``'s month/day: a policy or
    plan starting 15 March has years running 15 March to the next
    14 March inclusive, whatever the calendar year does.
    """
    offset = on.year - anchor.year
    if on < add_months(anchor, offset * 12):
        offset -= 1
    return add_months(anchor, offset * 12), add_months(anchor, (offset + 1) * 12)
