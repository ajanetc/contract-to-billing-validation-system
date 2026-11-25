"""Tests for modeled billing-setup variance on recurring and one-time findings."""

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


def test_price_mismatch_computes_exact_modeled_variance():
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


def test_discount_running_too_long_computes_negative_modeled_variance():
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


def test_frequency_mismatch_reports_first_period_cadence_separately():
    expected = [_row(unit_price="1000.00", billing_frequency="monthly")]
    configured = [_row(unit_price="1000.00", billing_frequency="annual")]
    findings = compare_billing_setup(
        expected, configured, fields=("billing_frequency",)
    )

    exposures = estimate_recurring_exposures(findings, expected, configured)
    summary = summarize_family_exposure(findings, exposures, [], [])

    assert len(exposures) == 1
    assert exposures[0].basis == "first_period_cadence"
    assert exposures[0].expected_amount == Decimal("1000.00")
    assert exposures[0].actual_amount == Decimal("12000.00")
    assert exposures[0].variance == Decimal("11000.00")
    assert exposures[0].exposure == Decimal("11000.00")

    # Standalone cadence variance stays out of charge_exposure_by_currency.
    assert summary.charge_exposure_by_currency == {}
    assert summary.net_charge_variance_by_currency == {}
    assert summary.cadence_exposure_by_currency == {"USD": Decimal("11000.00")}
    assert summary.net_cadence_variance_by_currency == {"USD": Decimal("11000.00")}
    assert summary.is_complete


def test_unknown_discount_or_missing_expected_currency_stays_unknown():
    expected = [_row(discount_percent=None, currency=None)]
    configured = [_row(discount_percent="0", currency="USD")]
    findings = compare_billing_setup(
        expected, configured, fields=("discount_percent",)
    )

    exposures = estimate_recurring_exposures(
        findings, expected, configured, default_currency=None
    )
    summary = summarize_family_exposure(
        findings,
        exposures,
        [],
        [],
        skipped_recurring_fields=("unit_price",),
    )

    assert exposures[0].exposure is None
    assert exposures[0].basis == "unknown"
    assert summary.charge_exposure_by_currency == {}
    assert summary.quantified_finding_count == 0
    assert summary.unresolved_finding_count == 1
    assert summary.skipped_recurring_fields == ("unit_price",)
    assert not summary.is_complete


def test_summarize_family_exposure_separates_charge_and_cadence_without_double_counting():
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

    summary = summarize_family_exposure(findings, exposures, [], [])

    # Accrual: 12 * 100 = 1200 vs 12 * 2 * 150 = 3600 -> 2400 counted once.
    # First-period cadence: 100 vs 3600 -> 3500 reported separately, not mixed or dropped.
    assert summary.charge_exposure_by_currency == {"USD": Decimal("2400.00")}
    assert summary.net_charge_variance_by_currency == {"USD": Decimal("2400.00")}
    assert summary.cadence_exposure_by_currency == {"USD": Decimal("3500.00")}
    assert summary.net_cadence_variance_by_currency == {"USD": Decimal("3500.00")}
    assert summary.quantified_finding_count == 3
    assert summary.unresolved_finding_count == 0
    assert summary.is_complete


def test_summarize_family_exposure_distinguishes_gross_and_net_variance():
    expected = [_row(unit_price="4410.00", billing_frequency="annual")]
    configured = [_row(unit_price="4851.00", billing_frequency="annual")]
    rec_findings = compare_billing_setup(
        expected, configured, fields=("unit_price",)
    )
    rec_exposures = estimate_recurring_exposures(
        rec_findings, expected, configured
    )

    extracted_one_time = [
        {
            "family_id": "F001",
            "kind": "fee",
            "description": "Onboarding fee",
            "amount": Decimal("1500.00"),
            "currency": "USD",
        }
    ]
    ot_findings = compare_extracted_one_time_items(extracted_one_time, [])
    ot_exposures = estimate_one_time_exposures(
        ot_findings, extracted_one_time, []
    )

    summary = summarize_family_exposure(
        rec_findings, rec_exposures, ot_findings, ot_exposures
    )

    # +5292.00 recurring and -1500.00 missing fee -> gross 6792.00, net +3792.00.
    assert summary.charge_exposure_by_currency == {"USD": Decimal("6792.00")}
    assert summary.net_charge_variance_by_currency == {"USD": Decimal("3792.00")}
    assert summary.quantified_finding_count == 2
    assert summary.unresolved_finding_count == 0


def test_ambiguous_one_time_descriptions_stay_unresolved_in_exposure():
    extracted = [
        {
            "family_id": "F001",
            "kind": "fee",
            "description": "Implementation fee",
            "amount": Decimal("1500.00"),
            "currency": "USD",
        }
    ]
    configured = [
        {
            "item_id": "T0001",
            "family_id": "F001",
            "kind": "fee",
            "charge_date": "2026-01-01",
            "description": "Onboarding fee",
            "amount": "1500.00",
            "currency": "USD",
        }
    ]

    findings = compare_extracted_one_time_items(extracted, configured)
    exposures = estimate_one_time_exposures(findings, extracted, configured)
    summary = summarize_family_exposure([], [], findings, exposures)

    assert len(findings) == 2
    assert all(f.status == "needs_review" for f in findings)
    assert all(exp.exposure is None and exp.basis == "unknown" for exp in exposures)
    assert summary.charge_exposure_by_currency == {}
    assert summary.unresolved_finding_count == 2
    assert not summary.is_complete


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
