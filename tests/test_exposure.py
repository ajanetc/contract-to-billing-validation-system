"""Tests for dollar exposure calculations on recurring and one-time findings."""

from datetime import date
from decimal import Decimal

from contract_billing.billing.comparison import compare_billing_setup
from contract_billing.billing.exposure import (
    estimate_one_time_exposures,
    estimate_recurring_exposures,
    summarize_family_exposure,
)
from contract_billing.billing.one_time_comparison import (
    compare_extracted_one_time_items,
)


def _row(**overrides):
    base = {
        "family_id": "F001",
        "sku": "SKU-1",
        "quantity": 1,
        "unit_price": "1000.00",
        "discount_percent": "0",
        "discount_end_date": None,
        "billing_frequency": "monthly",
        "start_date": "2026-01-01",
        "end_date": "2026-12-31",
        "currency": "USD",
    }
    base.update(overrides)
    return base


def test_price_mismatch_computes_exact_overcharge():
    expected = [_row(unit_price="4410.00", billing_frequency="annual")]
    configured = [_row(unit_price="4851.00", billing_frequency="annual")]
    findings = compare_billing_setup(expected, configured, fields=("unit_price",))

    exposures = estimate_recurring_exposures(findings, expected, configured)

    assert len(exposures) == 1
    assert exposures[0].currency == "USD"
    assert exposures[0].expected_amount == Decimal("52920.00")
    assert exposures[0].actual_amount == Decimal("58212.00")
    assert exposures[0].variance == Decimal("5292.00")
    assert exposures[0].exposure == Decimal("5292.00")
    assert exposures[0].basis == "segment_accrual"


def test_extra_coverage_after_termination_uses_daily_proration():
    expected = [_row(quantity=10, unit_price="31.00", end_date="2025-12-31", start_date="2025-01-01")]
    configured = [_row(quantity=10, unit_price="31.00", end_date="2026-01-16", start_date="2025-01-01")]
    findings = compare_billing_setup(expected, configured)

    exposures = estimate_recurring_exposures(findings, expected, configured)

    assert len(exposures) == 1
    assert findings[0].start_date == date(2026, 1, 1)
    assert findings[0].end_date == date(2026, 1, 16)
    assert exposures[0].expected_amount == Decimal("0.00")
    assert exposures[0].actual_amount == Decimal("160.00")
    assert exposures[0].variance == Decimal("160.00")
    assert exposures[0].exposure == Decimal("160.00")


def test_discount_running_too_long_computes_underbilling_variance():
    expected = [
        _row(
            quantity=10,
            unit_price="100.00",
            discount_percent="20",
            discount_end_date="2026-02-28",
            billing_frequency="quarterly",
        )
    ]
    configured = [
        _row(
            quantity=10,
            unit_price="100.00",
            discount_percent="20",
            discount_end_date="2026-03-31",
            billing_frequency="quarterly",
        )
    ]
    findings = compare_billing_setup(
        expected, configured, fields=("discount_percent", "discount_end_date")
    )

    exposures = estimate_recurring_exposures(findings, expected, configured)

    assert len(exposures) == 1
    assert exposures[0].expected_amount == Decimal("11600.00")
    assert exposures[0].actual_amount == Decimal("11400.00")
    assert exposures[0].variance == Decimal("-200.00")
    assert exposures[0].exposure == Decimal("200.00")


def test_frequency_mismatch_reports_first_period_cadence_exposure():
    expected = [_row(unit_price="1000.00", billing_frequency="monthly")]
    configured = [_row(unit_price="1000.00", billing_frequency="annual")]
    findings = compare_billing_setup(
        expected, configured, fields=("billing_frequency",)
    )

    exposures = estimate_recurring_exposures(findings, expected, configured)

    assert len(exposures) == 1
    assert exposures[0].basis == "first_period_cadence"
    assert exposures[0].expected_amount == Decimal("1000.00")
    assert exposures[0].actual_amount == Decimal("12000.00")
    assert exposures[0].variance == Decimal("11000.00")
    assert exposures[0].exposure == Decimal("11000.00")


def test_unknown_discount_or_missing_expected_currency_stays_unknown():
    expected = [_row(discount_percent=None, currency=None)]
    configured = [_row(discount_percent="0", currency="USD")]
    findings = compare_billing_setup(
        expected, configured, fields=("discount_percent",)
    )

    exposures = estimate_recurring_exposures(
        findings, expected, configured, default_currency=None
    )

    assert exposures[0].exposure is None
    assert exposures[0].basis == "unknown"


def test_summarize_family_exposure_does_not_double_count_same_segment():
    expected = [
        _row(quantity=1, unit_price="100.00", billing_frequency="monthly")
    ]
    configured = [
        _row(quantity=2, unit_price="150.00", billing_frequency="annual")
    ]
    findings = compare_billing_setup(
        expected,
        configured,
        fields=("quantity", "unit_price", "billing_frequency"),
    )
    exposures = estimate_recurring_exposures(findings, expected, configured)

    totals = summarize_family_exposure(findings, exposures, [], [])

    # Expected: 12 * 100 = 1200; Actual: 12 * 2 * 150 = 3600 -> 2400 once.
    assert totals == {"USD": Decimal("2400.00")}


def test_one_time_missing_credit_and_missing_fee_signs():
    extracted = [
        {
            "family_id": "F008",
            "kind": "credit",
            "description": "Migration credit",
            "amount": Decimal("2500.00"),
            "currency": "USD",
        },
        {
            "family_id": "F008",
            "kind": "fee",
            "description": "Onboarding fee",
            "amount": Decimal("1500.00"),
            "currency": "USD",
        },
    ]
    findings = compare_extracted_one_time_items(extracted, [])
    exposures = estimate_one_time_exposures(findings, extracted, [])

    by_desc = {f.description: exp for f, exp in zip(findings, exposures)}
    assert by_desc["Migration credit"].variance == Decimal("2500.00")
    assert by_desc["Migration credit"].exposure == Decimal("2500.00")
    assert by_desc["Onboarding fee"].variance == Decimal("-1500.00")
    assert by_desc["Onboarding fee"].exposure == Decimal("1500.00")
