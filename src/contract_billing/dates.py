"""Date helpers."""
from __future__ import annotations

import calendar
from datetime import date, timedelta


def add_months(d: date, months: int) -> date:
    """Same day-of-month `months` later, clamped to month end (Jan 31 + 1 = Feb 28/29)."""
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def days_in_month(d: date) -> int:
    return calendar.monthrange(d.year, d.month)[1]


def daterange(start: date, end: date):
    """Inclusive day iterator."""
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def term_end(service_start: date, term_months: int) -> date:
    """Last day of a term: 12-month term from 2026-01-15 ends 2027-01-14."""
    return add_months(service_start, term_months) - timedelta(days=1)
