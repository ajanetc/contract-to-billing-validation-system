"""Independently human verified golden tests for the expected billing schedule.

Each test case in this module is calculated independently from the raw contract
PDFs (without calling schedule.py to derive expected outputs) and frozen as
hardcoded constants. This breaks circular validation where dataset.py imports
build_schedule() to generate expected_schedule.csv.

Official spec verified:
- Anniversary-cycle proration (Option A): full unsplit cycles equal
  quantity * monthly_unit_price * cycle_months (less active discount); partial or
  split cycles prorate by active_days / cycle_days over the natural unclipped cycle
- Discounts apply inclusively through discount_end_date
- Rounding: per (period, SKU) line, half-up to cents
- Terminations cut the final billing period at the termination date
- One-time fees and credits land in the period containing their charge date
  (credits are negative)
"""

from datetime import date
from decimal import Decimal

from contract_billing.billing.schedule import OneTimeEvent, TermWindow, build_schedule
from contract_billing.schemas import BillingFrequency, EffectiveTerm


# ---------------------------------------------------------------------------
# Golden Case #1: F021 (Riverbend Hospitality Group LLC) - Mid-month start, staggered 3m/6m/full-term discounts, early termination
# ---------------------------------------------------------------------------

def _f021_terms() -> list[EffectiveTerm]:
    """Ground-truth terms read directly from OF-2025-0021.pdf & TRM-0021-01.pdf."""
    start = date(2025, 4, 9)
    # Original term end 2028-04-08, cut at close of 2026-12-30 by TRM-0021-01
    term_end = date(2026, 12, 30)
    common = dict(
        family_id="F021",
        customer_name="Riverbend Hospitality Group LLC",
        start_date=start,
        end_date=term_end,
        billing_frequency=BillingFrequency.QUARTERLY,
        currency="USD",
        source_document="OF-2025-0021",
    )
    return [
        # 5% discount for first 6 months (2025-04-09 through 2025-10-08)
        EffectiveTerm(
            sku="PLT-CORE",
            description="Platform Subscription - Core",
            quantity=1,
            unit_price=Decimal("1500.00"),
            discount_percent=Decimal("5"),
            discount_end_date=date(2025, 10, 8),
            **common,
        ),
        # 10% discount for first 3 months (2025-04-09 through 2025-07-08)
        EffectiveTerm(
            sku="SEAT-PRO",
            description="Professional User Seat",
            quantity=105,
            unit_price=Decimal("62.50"),
            discount_percent=Decimal("10"),
            discount_end_date=date(2025, 7, 8),
            **common,
        ),
        # 5% discount for full term (through terminated end date 2026-12-30)
        EffectiveTerm(
            sku="SUP-PREM",
            description="Premium Support",
            quantity=1,
            unit_price=Decimal("825.00"),
            discount_percent=Decimal("5"),
            discount_end_date=term_end,
            **common,
        ),
    ]


def test_golden_f021_mid_month_discounts_and_early_termination():
    """F021: Quarterly mid-month start, staggered 3m/6m/full-term discounts, early termination."""
    window = TermWindow(
        family_id="F021",
        term_document="OF-2025-0021",
        start=date(2025, 4, 9),
        end=date(2026, 12, 30),
        billing_frequency=BillingFrequency.QUARTERLY,
        currency="USD",
    )
    lines = build_schedule([window], _f021_terms())

    # Frozen independently calculated (period_start, period_end, sku, amount) tuples
    expected = [
        # Q1: 2025-04-09 to 2025-07-08 (full 91/91-day cycle; all 3 discounts active)
        (date(2025, 4, 9), date(2025, 7, 8), "PLT-CORE", Decimal("4275.00")),
        (date(2025, 4, 9), date(2025, 7, 8), "SEAT-PRO", Decimal("17718.75")),
        (date(2025, 4, 9), date(2025, 7, 8), "SUP-PREM", Decimal("2351.25")),
        # Q2: 2025-07-09 to 2025-10-08 (full 92/92-day cycle; SEAT-PRO discount expired)
        (date(2025, 7, 9), date(2025, 10, 8), "PLT-CORE", Decimal("4275.00")),
        (date(2025, 7, 9), date(2025, 10, 8), "SEAT-PRO", Decimal("19687.50")),
        (date(2025, 7, 9), date(2025, 10, 8), "SUP-PREM", Decimal("2351.25")),
        # Q3: 2025-10-09 to 2026-01-08 (full 92/92-day cycle; PLT-CORE discount expired)
        (date(2025, 10, 9), date(2026, 1, 8), "PLT-CORE", Decimal("4500.00")),
        (date(2025, 10, 9), date(2026, 1, 8), "SEAT-PRO", Decimal("19687.50")),
        (date(2025, 10, 9), date(2026, 1, 8), "SUP-PREM", Decimal("2351.25")),
        # Q4: 2026-01-09 to 2026-04-08 (full 90/90-day cycle = exact 3.0 mo)
        (date(2026, 1, 9), date(2026, 4, 8), "PLT-CORE", Decimal("4500.00")),
        (date(2026, 1, 9), date(2026, 4, 8), "SEAT-PRO", Decimal("19687.50")),
        (date(2026, 1, 9), date(2026, 4, 8), "SUP-PREM", Decimal("2351.25")),
        # Q5: 2026-04-09 to 2026-07-08 (full 91/91-day cycle = exact 3.0 mo)
        (date(2026, 4, 9), date(2026, 7, 8), "PLT-CORE", Decimal("4500.00")),
        (date(2026, 4, 9), date(2026, 7, 8), "SEAT-PRO", Decimal("19687.50")),
        (date(2026, 4, 9), date(2026, 7, 8), "SUP-PREM", Decimal("2351.25")),
        # Q6: 2026-07-09 to 2026-10-08 (full 92/92-day cycle = exact 3.0 mo)
        (date(2026, 7, 9), date(2026, 10, 8), "PLT-CORE", Decimal("4500.00")),
        (date(2026, 7, 9), date(2026, 10, 8), "SEAT-PRO", Decimal("19687.50")),
        (date(2026, 7, 9), date(2026, 10, 8), "SUP-PREM", Decimal("2351.25")),
        # Q7: 2026-10-09 to 2026-12-30 (83 of 92 natural cycle days 2026-10-09..2027-01-08)
        (date(2026, 10, 9), date(2026, 12, 30), "PLT-CORE", Decimal("4059.78")),
        (date(2026, 10, 9), date(2026, 12, 30), "SEAT-PRO", Decimal("17761.55")),
        (date(2026, 10, 9), date(2026, 12, 30), "SUP-PREM", Decimal("2121.24")),
    ]

    actual = [(ln.period_start, ln.period_end, ln.sku, ln.amount) for ln in lines]
    assert actual == expected
    assert sum(ln.amount for ln in lines) == Decimal("180756.32")


# ---------------------------------------------------------------------------
# Golden Case #2: F008 (Sagebrush Energy Services LLC) - Calendar-aligned quarterly initial term with fee + credit, plus annual renewal
# ---------------------------------------------------------------------------

def _f008_windows() -> list[TermWindow]:
    return [
        TermWindow(
            family_id="F008",
            term_document="OF-2025-0008",
            start=date(2025, 9, 1),
            end=date(2026, 8, 31),
            billing_frequency=BillingFrequency.QUARTERLY,
            currency="USD",
        ),
        TermWindow(
            family_id="F008",
            term_document="RNW-0008-01",
            start=date(2026, 9, 1),
            end=date(2027, 8, 31),
            billing_frequency=BillingFrequency.ANNUAL,
            currency="USD",
        ),
    ]


def _f008_terms() -> list[EffectiveTerm]:
    """Ground-truth terms read directly from OF-2025-0008.pdf & RNW-0008-01.pdf."""
    y1 = dict(
        family_id="F008",
        customer_name="Sagebrush Energy Services LLC",
        start_date=date(2025, 9, 1),
        end_date=date(2026, 8, 31),
        billing_frequency=BillingFrequency.QUARTERLY,
        currency="USD",
        source_document="OF-2025-0008",
        discount_percent=Decimal("0"),
        discount_end_date=None,
    )
    y2 = dict(
        family_id="F008",
        customer_name="Sagebrush Energy Services LLC",
        start_date=date(2026, 9, 1),
        end_date=date(2027, 8, 31),
        billing_frequency=BillingFrequency.ANNUAL,
        currency="USD",
        source_document="RNW-0008-01",
        discount_percent=Decimal("0"),
        discount_end_date=None,
    )
    return [
        # Year 1 (OF-2025-0008)
        EffectiveTerm(
            sku="PLT-ENT",
            description="Platform Subscription - Enterprise",
            quantity=1,
            unit_price=Decimal("4200.00"),
            **y1,
        ),
        EffectiveTerm(
            sku="SUP-PREM",
            description="Premium Support",
            quantity=1,
            unit_price=Decimal("750.00"),
            **y1,
        ),
        # Year 2 Renewal (RNW-0008-01, 5% uplift, switched to annual billing)
        EffectiveTerm(
            sku="PLT-ENT",
            description="Platform Subscription - Enterprise",
            quantity=1,
            unit_price=Decimal("4410.00"),
            **y2,
        ),
        EffectiveTerm(
            sku="SUP-PREM",
            description="Premium Support",
            quantity=1,
            unit_price=Decimal("787.50"),
            **y2,
        ),
    ]


def _f008_one_time() -> list[OneTimeEvent]:
    """One-time fee and credit applied on Service Start Date (2025-09-01)."""
    return [
        OneTimeEvent(
            kind="fee",
            amount=Decimal("1500.00"),
            charge_date=date(2025, 9, 1),
            description="Onboarding fee",
        ),
        OneTimeEvent(
            kind="credit",
            amount=Decimal("2500.00"),
            charge_date=date(2025, 9, 1),
            description="Migration credit",
        ),
    ]


def test_golden_f008_one_time_fee_credit_and_annual_renewal():
    """F008: Calendar-aligned quarterly initial term with fee + credit, plus annual renewal."""
    lines = build_schedule(_f008_windows(), _f008_terms(), _f008_one_time())

    # Frozen independently calculated (term_doc, period_start, period_end, charge_type, sku, amount)
    expected = [
        # Y1 Q1: 2025-09-01 to 2025-11-30 (3 full calendar months + fee + credit)
        ("OF-2025-0008", date(2025, 9, 1), date(2025, 11, 30), "recurring", "PLT-ENT", Decimal("12600.00")),
        ("OF-2025-0008", date(2025, 9, 1), date(2025, 11, 30), "recurring", "SUP-PREM", Decimal("2250.00")),
        ("OF-2025-0008", date(2025, 9, 1), date(2025, 11, 30), "fee", None, Decimal("1500.00")),
        ("OF-2025-0008", date(2025, 9, 1), date(2025, 11, 30), "credit", None, Decimal("-2500.00")),
        # Y1 Q2: 2025-12-01 to 2026-02-28
        ("OF-2025-0008", date(2025, 12, 1), date(2026, 2, 28), "recurring", "PLT-ENT", Decimal("12600.00")),
        ("OF-2025-0008", date(2025, 12, 1), date(2026, 2, 28), "recurring", "SUP-PREM", Decimal("2250.00")),
        # Y1 Q3: 2026-03-01 to 2026-05-31
        ("OF-2025-0008", date(2026, 3, 1), date(2026, 5, 31), "recurring", "PLT-ENT", Decimal("12600.00")),
        ("OF-2025-0008", date(2026, 3, 1), date(2026, 5, 31), "recurring", "SUP-PREM", Decimal("2250.00")),
        # Y1 Q4: 2026-06-01 to 2026-08-31
        ("OF-2025-0008", date(2026, 6, 1), date(2026, 8, 31), "recurring", "PLT-ENT", Decimal("12600.00")),
        ("OF-2025-0008", date(2026, 6, 1), date(2026, 8, 31), "recurring", "SUP-PREM", Decimal("2250.00")),
        # Y2 Renewal: 2026-09-01 to 2027-08-31 (12 full calendar months, 5% uplift)
        ("RNW-0008-01", date(2026, 9, 1), date(2027, 8, 31), "recurring", "PLT-ENT", Decimal("52920.00")),
        ("RNW-0008-01", date(2026, 9, 1), date(2027, 8, 31), "recurring", "SUP-PREM", Decimal("9450.00")),
    ]

    actual = [
        (ln.term_document, ln.period_start, ln.period_end, ln.charge_type, ln.sku, ln.amount)
        for ln in lines
    ]
    assert actual == expected
    assert sum(ln.amount for ln in lines) == Decimal("120770.00")


# ---------------------------------------------------------------------------
# Golden Case #3: Mid-quarter amendment + mid-quarter discount expiration
# ---------------------------------------------------------------------------

def test_golden_mid_quarter_amendment_and_mid_quarter_discount_expiration():
    """Hand-worked Q1 split across quantity amendment (Mar 1) and discount expiry (Mar 15).

    Window: 2026-01-15 to 2026-07-14 (Quarterly).
    Q1 natural cycle: 2026-01-15..2026-04-14 = 17 + 28 + 31 + 14 = 90 days.
    - Segment 1 (2026-01-15..2026-02-28, 45 days): qty=10, price=$100, 20% off through 2026-03-15
      -> cycle_gross = $3,000; all 45 days discounted -> weighted_days = 36 -> $3,000 * 36 / 90 = $1,200.00.
    - Segment 2 (2026-03-01..2026-07-14, clipped to Q1 = 45 days): qty=20, price=$100, 20% off through 2026-03-15
      -> cycle_gross = $6,000; 15 disc days (12.0) + 30 full days = 42 weighted_days -> $6,000 * 42 / 90 = $2,800.00.
    - Q1 total = $1,200.00 + $2,800.00 = $4,000.00.
    - Q2 (2026-04-15..2026-07-14, 91/91 days, post-discount): $6,000.00.
    """
    window = TermWindow(
        family_id="FGOLD-3",
        term_document="OF-GOLD-3",
        start=date(2026, 1, 15),
        end=date(2026, 7, 14),
        billing_frequency=BillingFrequency.QUARTERLY,
        currency="USD",
    )
    terms = [
        EffectiveTerm(
            family_id="FGOLD-3",
            customer_name="Golden Test Co.",
            sku="SEAT-STD",
            description="Standard User Seat",
            quantity=10,
            unit_price=Decimal("100.00"),
            discount_percent=Decimal("20"),
            discount_end_date=date(2026, 3, 15),
            start_date=date(2026, 1, 15),
            end_date=date(2026, 2, 28),
            billing_frequency=BillingFrequency.QUARTERLY,
            currency="USD",
            source_document="OF-GOLD-3",
        ),
        EffectiveTerm(
            family_id="FGOLD-3",
            customer_name="Golden Test Co.",
            sku="SEAT-STD",
            description="Standard User Seat",
            quantity=20,
            unit_price=Decimal("100.00"),
            discount_percent=Decimal("20"),
            discount_end_date=date(2026, 3, 15),
            start_date=date(2026, 3, 1),
            end_date=date(2026, 7, 14),
            billing_frequency=BillingFrequency.QUARTERLY,
            currency="USD",
            source_document="AMD-GOLD-3",
        ),
    ]

    lines = build_schedule([window], terms)
    actual = [(ln.period_start, ln.period_end, ln.amount) for ln in lines]
    assert actual == [
        (date(2026, 1, 15), date(2026, 4, 14), Decimal("4000.00")),
        (date(2026, 4, 15), date(2026, 7, 14), Decimal("6000.00")),
    ]
    assert sum(ln.amount for ln in lines) == Decimal("10000.00")


# ---------------------------------------------------------------------------
# Golden Case #4: Jan 31 monthly start crossing leap-year Feb (2028-02-29)
# ---------------------------------------------------------------------------

def test_golden_jan_31_leap_year_monthly_cycles_bill_exact_one_x():
    """Jan 31, 2028 monthly start across leap-year Feb (2028-02-29) bills exact 1.0x per cycle."""
    window = TermWindow(
        family_id="FGOLD-4",
        term_document="OF-GOLD-4",
        start=date(2028, 1, 31),
        end=date(2028, 4, 29),
        billing_frequency=BillingFrequency.MONTHLY,
        currency="USD",
    )
    terms = [
        EffectiveTerm(
            family_id="FGOLD-4",
            customer_name="Leap Year Corp.",
            sku="PLT-CORE",
            description="Platform Subscription - Core",
            quantity=3,
            unit_price=Decimal("125.00"),
            discount_percent=Decimal("0"),
            discount_end_date=None,
            start_date=date(2028, 1, 31),
            end_date=date(2028, 4, 29),
            billing_frequency=BillingFrequency.MONTHLY,
            currency="USD",
            source_document="OF-GOLD-4",
        )
    ]

    lines = build_schedule([window], terms)
    actual = [(ln.period_start, ln.period_end, ln.amount) for ln in lines]
    assert actual == [
        # Cycle 1: 29/29 days (clamped at 2028-02-29 - 1 day = 2028-02-28)
        (date(2028, 1, 31), date(2028, 2, 28), Decimal("375.00")),
        # Cycle 2: 31/31 days crossing leap day 2028-02-29 through 2028-03-30
        (date(2028, 2, 29), date(2028, 3, 30), Decimal("375.00")),
        # Cycle 3: 30/30 days (2028-03-31 through 2028-04-29)
        (date(2028, 3, 31), date(2028, 4, 29), Decimal("375.00")),
    ]
    assert sum(ln.amount for ln in lines) == Decimal("1125.00")