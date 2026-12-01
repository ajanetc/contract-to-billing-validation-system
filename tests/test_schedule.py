"""Hand-worked examples for the expected billing schedule rules."""
from datetime import date
from decimal import Decimal

from contract_billing.billing.schedule import (
    OneTimeEvent, TermWindow, billing_periods, build_schedule, recurring_amount,
)
from contract_billing.schemas import BillingFrequency, EffectiveTerm

M, Q, A = BillingFrequency.MONTHLY, BillingFrequency.QUARTERLY, BillingFrequency.ANNUAL


def term(qty, price, start, end, disc="0", disc_end=None, freq=M, sku="SEAT-STD", src="OF-1"):
    return EffectiveTerm(family_id="F1", customer_name="Acme", sku=sku, description=sku, quantity=qty,
                         unit_price=Decimal(price), discount_percent=Decimal(disc), discount_end_date=disc_end,
                         start_date=start, end_date=end, billing_frequency=freq, currency="USD", source_document=src)


def window(start, end, freq=M):
    return TermWindow(family_id="F1", term_document="OF-1", start=start, end=end, billing_frequency=freq, currency="USD")


def test_amendment_mid_year_with_full_year_discount():
    # 100 licenses at $20, 15% off all year; amendment to 150 from July 1.
    year_end = date(2026, 12, 31)
    terms = [term(100, "20.00", date(2026, 1, 1), date(2026, 6, 30), "15", year_end),
             term(150, "20.00", date(2026, 7, 1), year_end, "15", year_end, src="AMD-1")]
    lines = build_schedule([window(date(2026, 1, 1), year_end)], terms)
    amounts = [ln.amount for ln in lines]
    assert amounts == [Decimal("1700.00")] * 6 + [Decimal("2550.00")] * 6
    assert sum(amounts[:6]) == Decimal("10200.00")
    assert sum(amounts[6:]) == Decimal("15300.00")


def test_daily_proration_partial_month():
    # Unknown-frequency fallback: 10 seats at $31 from Jan 16..31 -> 16/31 * 310 = 160.00
    t = term(10, "31.00", date(2026, 1, 16), date(2027, 1, 15))
    assert recurring_amount([t], date(2026, 1, 16), date(2026, 1, 31)) == Decimal("160.00")
    # Anniversary-cycle proration (Option A): full unsplit cycle Jan 16 - Feb 15 = exact 1.0x ($310.00)
    lines = build_schedule([window(date(2026, 1, 16), date(2027, 1, 15))], [t])
    assert (lines[0].period_start, lines[0].period_end) == (date(2026, 1, 16), date(2026, 2, 15))
    assert [ln.amount for ln in lines] == [Decimal("310.00")] * 12
    # Clipped partial cycle Jan 16 - Jan 31 (16 of 31 days in Jan 16 - Feb 15 cycle) -> 160.00
    clipped = build_schedule([window(date(2026, 1, 16), date(2026, 1, 31))], [t])
    assert len(clipped) == 1
    assert (clipped[0].period_start, clipped[0].period_end) == (date(2026, 1, 16), date(2026, 1, 31))
    assert clipped[0].amount == Decimal("160.00")


def test_quarterly_discount_ends_mid_period():
    # Q1 (Jan 1 - Mar 31 = 90 days): 59 discounted days @ 20% off (47.2) + 31 full days = 78.2 / 90 * $3,000 = $2,606.67
    t = term(10, "100.00", date(2026, 1, 1), date(2026, 12, 31), "20", date(2026, 2, 28), freq=Q)
    lines = build_schedule([window(date(2026, 1, 1), date(2026, 12, 31), Q)], [t])
    assert [ln.amount for ln in lines] == [Decimal("2606.67"), Decimal("3000.00"), Decimal("3000.00"), Decimal("3000.00")]


def test_annual_full_year_equals_twelve_months():
    t = term(1, "1500.00", date(2026, 3, 1), date(2027, 2, 28), freq=A, sku="PLT-CORE")
    lines = build_schedule([window(date(2026, 3, 1), date(2027, 2, 28), A)], [t])
    assert len(lines) == 1 and lines[0].amount == Decimal("18000.00")


def test_periods_cut_at_termination():
    w = window(date(2026, 1, 1), date(2026, 5, 10), Q)
    assert billing_periods(w) == [(date(2026, 1, 1), date(2026, 3, 31)), (date(2026, 4, 1), date(2026, 5, 10))]


def test_one_time_items_land_in_containing_period_and_credits_are_negative():
    t = term(10, "35.00", date(2026, 1, 1), date(2026, 12, 31))
    events = [OneTimeEvent("fee", Decimal("1500.00"), date(2026, 1, 1), "Onboarding fee"),
              OneTimeEvent("credit", Decimal("400.00"), date(2026, 3, 15), "Service credit")]
    lines = build_schedule([window(date(2026, 1, 1), date(2026, 12, 31))], [t], events)
    fee = next(ln for ln in lines if ln.charge_type == "fee")
    credit = next(ln for ln in lines if ln.charge_type == "credit")
    assert fee.period_start == date(2026, 1, 1) and fee.amount == Decimal("1500.00")
    assert credit.period_start == date(2026, 3, 1) and credit.amount == Decimal("-400.00")
