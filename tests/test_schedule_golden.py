"""Independently human verified golden tests for the expected billing schedule.

Each test case in this module is calculated independently from the raw contract
PDFs (without calling schedule.py to derive expected outputs) and frozen as
hardcoded constants. This breaks circular validation where dataset.py imports
build_schedule() to generate expected_schedule.csv.

Official spec verified:
- Daily accrual: quantity * monthly_unit_price / days_in_calendar_month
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
        # Q1: 2025-04-09 to 2025-07-08 (2.991398 mo; all 3 discounts active)
        (date(2025, 4, 9), date(2025, 7, 8), "PLT-CORE", Decimal("4262.74")),
        (date(2025, 4, 9), date(2025, 7, 8), "SEAT-PRO", Decimal("17667.94")),
        (date(2025, 4, 9), date(2025, 7, 8), "SUP-PREM", Decimal("2344.51")),
        # Q2: 2025-07-09 to 2025-10-08 (3.000000 mo; SEAT-PRO discount expired)
        (date(2025, 7, 9), date(2025, 10, 8), "PLT-CORE", Decimal("4275.00")),
        (date(2025, 7, 9), date(2025, 10, 8), "SEAT-PRO", Decimal("19687.50")),
        (date(2025, 7, 9), date(2025, 10, 8), "SUP-PREM", Decimal("2351.25")),
        # Q3: 2025-10-09 to 2026-01-08 (3.000000 mo; PLT-CORE discount expired)
        (date(2025, 10, 9), date(2026, 1, 8), "PLT-CORE", Decimal("4500.00")),
        (date(2025, 10, 9), date(2026, 1, 8), "SEAT-PRO", Decimal("19687.50")),
        (date(2025, 10, 9), date(2026, 1, 8), "SUP-PREM", Decimal("2351.25")),
        # Q4: 2026-01-09 to 2026-04-08 (daily accrual > 3.0 mo across 31/28/31/30 days)
        (date(2026, 1, 9), date(2026, 4, 8), "PLT-CORE", Decimal("4512.90")),
        (date(2026, 1, 9), date(2026, 4, 8), "SEAT-PRO", Decimal("19743.95")),
        (date(2026, 1, 9), date(2026, 4, 8), "SUP-PREM", Decimal("2357.99")),
        # Q5: 2026-04-09 to 2026-07-08 (daily accrual < 3.0 mo; offsets Q4 variance)
        (date(2026, 4, 9), date(2026, 7, 8), "PLT-CORE", Decimal("4487.10")),
        (date(2026, 4, 9), date(2026, 7, 8), "SEAT-PRO", Decimal("19631.05")),
        (date(2026, 4, 9), date(2026, 7, 8), "SUP-PREM", Decimal("2344.51")),
        # Q6: 2026-07-09 to 2026-10-08 (3.000000 mo)
        (date(2026, 7, 9), date(2026, 10, 8), "PLT-CORE", Decimal("4500.00")),
        (date(2026, 7, 9), date(2026, 10, 8), "SEAT-PRO", Decimal("19687.50")),
        (date(2026, 7, 9), date(2026, 10, 8), "SUP-PREM", Decimal("2351.25")),
        # Q7: 2026-10-09 to 2026-12-30 (partial final quarter cut by TRM-0021-01)
        (date(2026, 10, 9), date(2026, 12, 30), "PLT-CORE", Decimal("4064.52")),
        (date(2026, 10, 9), date(2026, 12, 30), "SEAT-PRO", Decimal("17782.26")),
        (date(2026, 10, 9), date(2026, 12, 30), "SUP-PREM", Decimal("2123.71")),
    ]

    actual = [(ln.period_start, ln.period_end, ln.sku, ln.amount) for ln in lines]
    assert actual == expected
    assert sum(ln.amount for ln in lines) == Decimal("180714.43")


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