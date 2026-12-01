"""Expected billing schedule.

Documented rules (kept deliberately simple and explicit):
- Billing periods start on the term's service start date and repeat every 1, 3 or
  12 months (monthly / quarterly / annual). The last period is cut at term end.
- Recurring charges use anniversary-cycle proration: a full unsplit cycle bills
  quantity x monthly unit price x cycle_months (less any active discount). When a
  cycle is split by a mid-cycle start/end, amendment, termination, or discount
  expiration, each segment is prorated by its active days divided by the natural
  unclipped cycle length (cycle_days).
- daily_amount() and recurring_amount() remain available only as the
  unknown-frequency fallback when no cycle cadence is established.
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
class BillingPeriod:
    start: date
    end: date
    cycle_start: date
    cycle_end: date
    cycle_months: int


@dataclass(frozen=True)
class OneTimeEvent:
    kind: str  # "fee" | "credit"
    amount: Decimal  # positive
    charge_date: date
    description: str


def billing_period_cycles(window: TermWindow) -> list[BillingPeriod]:
    periods: list[BillingPeriod] = []
    i = 0
    step = window.billing_frequency.months
    while True:
        cycle_start = add_months(window.start, i * step)
        if cycle_start > window.end:
            return periods
        cycle_end = add_months(window.start, (i + 1) * step) - timedelta(days=1)
        end = min(cycle_end, window.end)
        periods.append(
            BillingPeriod(
                start=cycle_start,
                end=end,
                cycle_start=cycle_start,
                cycle_end=cycle_end,
                cycle_months=step,
            )
        )
        i += 1


def billing_periods(window: TermWindow) -> list[tuple[date, date]]:
    return [(bp.start, bp.end) for bp in billing_period_cycles(window)]


def period_recurring_amount(
    terms: list[EffectiveTerm], period: BillingPeriod
) -> Decimal:
    """Unrounded anniversary-cycle accrual of the given SKU segments over period."""
    cycle_days = Decimal((period.cycle_end - period.cycle_start).days + 1)
    cycle_months = Decimal(period.cycle_months)
    total = Decimal("0")
    for t in terms:
        s = max(period.start, t.start_date)
        e = min(period.end, t.end_date)
        if s > e:
            continue
        active_days = (e - s).days + 1
        if t.discount_percent and t.discount_end_date and s <= t.discount_end_date:
            disc_days = (min(e, t.discount_end_date) - s).days + 1
        else:
            disc_days = 0
        full_days = active_days - disc_days
        cycle_gross = Decimal(t.quantity) * t.unit_price * cycle_months
        weighted_days = (
            Decimal(full_days)
            + Decimal(disc_days) * (HUNDRED - t.discount_percent) / HUNDRED
        )
        total += cycle_gross * weighted_days / cycle_days
    return total


def daily_amount(term: EffectiveTerm, day: date) -> Decimal:
    rate = Decimal(term.quantity) * term.unit_price / Decimal(days_in_month(day))
    if term.discount_percent and term.discount_end_date and day <= term.discount_end_date:
        rate *= (HUNDRED - term.discount_percent) / HUNDRED
    return rate


def recurring_amount(terms: list[EffectiveTerm], start: date, end: date) -> Decimal:
    """Unrounded daily accrual fallback when billing frequency is unknown."""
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
        for bp in billing_period_cycles(w):
            p_start, p_end = bp.start, bp.end
            active = [t for t in terms if t.start_date <= p_end and t.end_date >= p_start]
            for sku in sorted({t.sku for t in active}):
                sku_terms = [t for t in active if t.sku == sku]
                amount = round_money(period_recurring_amount(sku_terms, bp))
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
