"""Expected billing schedule.

Documented rules (kept deliberately simple and explicit):
- Billing periods start on the term's service start date and repeat every 1, 3 or
  12 months (monthly / quarterly / annual). The last period is cut at term end.
- Recurring charges accrue daily: quantity x monthly unit price / days in that
  calendar month, less the discount on days up to the discount end date.
  A full calendar-aligned month therefore equals exactly quantity x unit price.
- Each (period, SKU) line is rounded to cents once, half up.
- One-time fees and credits land in the period containing their charge date.
  Credits are negative.
- The schedule shows what should be charged for each service period. It does not
  model invoice timing, payment, tax or revenue recognition.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from ..dates import add_months, daterange, days_in_month
from ..money import round_money
from ..schemas import BillingFrequency, EffectiveTerm, ScheduleLine

HUNDRED = Decimal("100")


@dataclass(frozen=True)
class TermWindow:
    family_id: str
    term_document: str
    start: date
    end: date  # inclusive, already cut by any termination
    billing_frequency: BillingFrequency
    currency: str


@dataclass(frozen=True)
class OneTimeEvent:
    kind: str  # "fee" | "credit"
    amount: Decimal  # positive
    charge_date: date
    description: str


def billing_periods(window: TermWindow) -> list[tuple[date, date]]:
    periods, i = [], 0
    step = window.billing_frequency.months
    while True:
        p_start = add_months(window.start, i * step)
        if p_start > window.end:
            return periods
        p_end = min(add_months(window.start, (i + 1) * step) - timedelta(days=1), window.end)
        periods.append((p_start, p_end))
        i += 1


def daily_amount(term: EffectiveTerm, day: date) -> Decimal:
    rate = Decimal(term.quantity) * term.unit_price / Decimal(days_in_month(day))
    if term.discount_percent and term.discount_end_date and day <= term.discount_end_date:
        rate *= (HUNDRED - term.discount_percent) / HUNDRED
    return rate


def recurring_amount(terms: list[EffectiveTerm], start: date, end: date) -> Decimal:
    """Unrounded daily accrual of the given SKU segments between start and end."""
    total = Decimal("0")
    for t in terms:
        s, e = max(start, t.start_date), min(end, t.end_date)
        for day in daterange(s, e):
            total += daily_amount(t, day)
    return total


def build_schedule(
    windows: list[TermWindow],
    terms: list[EffectiveTerm],
    one_time: list[OneTimeEvent] = (),
) -> list[ScheduleLine]:
    lines: list[ScheduleLine] = []
    for w in windows:
        for p_start, p_end in billing_periods(w):
            active = [t for t in terms if t.start_date <= p_end and t.end_date >= p_start]
            for sku in sorted({t.sku for t in active}):
                sku_terms = [t for t in active if t.sku == sku]
                amount = round_money(recurring_amount(sku_terms, p_start, p_end))
                if amount:
                    lines.append(ScheduleLine(
                        family_id=w.family_id, term_document=w.term_document,
                        period_start=p_start, period_end=p_end, charge_type="recurring",
                        sku=sku, description=sku_terms[0].description, amount=amount,
                        currency=w.currency,
                    ))
            for ev in one_time:
                if p_start <= ev.charge_date <= p_end:
                    sign = Decimal("-1") if ev.kind == "credit" else Decimal("1")
                    lines.append(ScheduleLine(
                        family_id=w.family_id, term_document=w.term_document,
                        period_start=p_start, period_end=p_end, charge_type=ev.kind,
                        sku=None, description=ev.description, amount=sign * ev.amount,
                        currency=w.currency,
                    ))
    return lines
