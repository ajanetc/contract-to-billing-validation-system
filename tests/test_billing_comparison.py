"""Tests for compare_billing_setup across coverage, prices, discounts, and frequencies."""

from datetime import date
from decimal import Decimal

import pytest

from contract_billing.billing.comparison import (
    DEFAULT_FIELDS,
    compare_billing_setup,
)

from conftest import billing_row


def _discount_row(percent="10", discount_end="2025-03-31", **overrides):
    return billing_row(
        discount_percent=percent,
        discount_end_date=discount_end,
        **overrides,
    )


def _find_field(results, field):
    return next(result for result in results if result.field == field)


# ---------- Core coverage, price, and safety ----------


def test_correct_setup_passes_even_when_rows_are_reordered():
    expected = [
        billing_row(sku="SKU-1"),
        billing_row(sku="SKU-2", quantity=2, unit_price="50.00"),
    ]
    configured = [
        billing_row(sku="SKU-2", quantity=2, unit_price="50.00"),
        billing_row(sku="SKU-1"),
    ]

    assert compare_billing_setup(expected, configured) == []


def test_wrong_price_is_reported():
    expected = [billing_row(unit_price="100.00")]
    configured = [billing_row(unit_price="110.00")]

    results = compare_billing_setup(expected, configured)
    price = _find_field(results, "unit_price")

    assert price.status == "mismatch"
    assert price.family_id == "F001"
    assert price.sku == "SKU-1"
    assert price.expected == Decimal("100.00")
    assert price.actual == Decimal("110.00")
    assert price.start_date == date(2025, 1, 1)
    assert price.end_date == date(2025, 12, 31)


def test_missing_start_period_is_reported():
    expected = [billing_row(start_date="2025-01-01")]
    configured = [billing_row(start_date="2025-02-01")]

    results = compare_billing_setup(expected, configured)
    missing = _find_field(results, "coverage")

    assert missing.status == "mismatch"
    assert missing.expected == "present"
    assert missing.actual == "missing"
    assert missing.start_date == date(2025, 1, 1)
    assert missing.end_date == date(2025, 1, 31)


def test_unknown_expected_price_requires_review():
    expected = [billing_row(unit_price=None)]
    configured = [billing_row(unit_price="100.00")]

    results = compare_billing_setup(expected, configured)
    price = _find_field(results, "unit_price")

    assert price.status == "needs_review"
    assert price.expected is None


def test_overlapping_setup_rows_require_review():
    expected = [billing_row()]
    configured = [billing_row(), billing_row(start_date="2025-06-01")]

    results = compare_billing_setup(expected, configured)
    review = _find_field(results, "coverage")

    assert review.status == "needs_review"
    assert review.start_date == date(2025, 6, 1)
    assert review.end_date == date(2025, 12, 31)


def test_extra_configured_period_is_reported():
    expected = [billing_row()]
    configured = [billing_row(end_date="2026-01-31")]

    results = compare_billing_setup(expected, configured)
    extra = _find_field(results, "coverage")

    assert extra.status == "mismatch"
    assert extra.expected == "missing"
    assert extra.actual == "present"
    assert extra.start_date == date(2026, 1, 1)
    assert extra.end_date == date(2026, 1, 31)


def test_amended_price_is_compared_only_from_effective_date():
    expected = [
        billing_row(unit_price="100.00", end_date="2025-06-30"),
        billing_row(unit_price="150.00", start_date="2025-07-01"),
    ]
    configured = [billing_row(unit_price="100.00")]

    results = compare_billing_setup(expected, configured)
    price_results = [r for r in results if r.field == "unit_price"]

    assert len(price_results) == 1
    assert price_results[0].start_date == date(2025, 7, 1)
    assert price_results[0].end_date == date(2025, 12, 31)


def test_unknown_configured_price_requires_review():
    expected = [billing_row()]
    configured = [billing_row(unit_price=None)]

    results = compare_billing_setup(expected, configured)
    price = _find_field(results, "unit_price")

    assert price.status == "needs_review"
    assert price.actual is None


def test_float_price_is_rejected():
    with pytest.raises(ValueError, match="Floats"):
        compare_billing_setup(
            [billing_row(unit_price=100.0)],
            [billing_row(unit_price="100.00")],
        )


# ---------- Discounts ----------


def test_matching_explicit_zero_and_numeric_formats_pass():
    assert compare_billing_setup(
        [billing_row(discount_percent="0")],
        [billing_row(discount_percent="0.00")],
        fields=("discount_percent",),
    ) == []
    assert compare_billing_setup(
        [billing_row(discount_percent="10.00")],
        [billing_row(discount_percent="10")],
        fields=("discount_percent",),
    ) == []


def test_missing_discount_is_reported():
    results = compare_billing_setup(
        [billing_row(discount_percent="10")],
        [billing_row(discount_percent="0")],
        fields=("discount_percent",),
    )
    discount = _find_field(results, "discount_percent")

    assert discount.status == "mismatch"
    assert discount.expected == Decimal("10")
    assert discount.actual == Decimal("0")


def test_unknown_discount_requires_review():
    missing_expected = compare_billing_setup(
        [billing_row(discount_percent=None)],
        [billing_row(discount_percent="0")],
        fields=("discount_percent",),
    )
    exp_finding = _find_field(missing_expected, "discount_percent")
    assert exp_finding.status == "needs_review"
    assert exp_finding.expected is None
    assert exp_finding.actual == Decimal("0")

    missing_actual = compare_billing_setup(
        [billing_row(discount_percent="10")],
        [billing_row(discount_percent=None)],
        fields=("discount_percent",),
    )
    act_finding = _find_field(missing_actual, "discount_percent")
    assert act_finding.status == "needs_review"
    assert act_finding.expected == Decimal("10")
    assert act_finding.actual is None


def test_matching_discount_end_date_and_zero_discounts_pass():
    fields = ("discount_percent", "discount_end_date")
    assert compare_billing_setup(
        [_discount_row()],
        [_discount_row()],
        fields=fields,
    ) == []
    assert compare_billing_setup(
        [_discount_row(percent="0", discount_end=None)],
        [_discount_row(percent="0", discount_end=None)],
        fields=fields,
    ) == []


def test_discount_running_too_long_is_reported():
    results = compare_billing_setup(
        [_discount_row(discount_end="2025-03-31")],
        [_discount_row(discount_end="2025-06-30")],
        fields=("discount_percent", "discount_end_date"),
    )
    end = _find_field(results, "discount_end_date")

    assert end.status == "mismatch"
    assert end.expected == date(2025, 3, 31)
    assert end.actual == date(2025, 6, 30)


def test_missing_end_date_for_positive_discount_requires_review():
    results = compare_billing_setup(
        [_discount_row(discount_end=None)],
        [_discount_row(discount_end="2025-03-31")],
        fields=("discount_percent", "discount_end_date"),
    )
    end = _find_field(results, "discount_end_date")

    assert end.status == "needs_review"
    assert end.expected is None


def test_missing_discount_does_not_require_a_zero_side_end_date():
    results = compare_billing_setup(
        [_discount_row(percent="10", discount_end="2025-03-31")],
        [_discount_row(percent="0", discount_end=None)],
        fields=("discount_percent", "discount_end_date"),
    )

    assert any(
        r.field == "discount_percent" and r.status == "mismatch"
        for r in results
    )
    assert not any(r.field == "discount_end_date" for r in results)


def test_unknown_discount_or_end_date_on_zero_discount_requires_review():
    fields = ("discount_percent", "discount_end_date")
    uncertain = compare_billing_setup(
        [_discount_row(percent=None, discount_end=None)],
        [_discount_row(percent="10", discount_end="2025-03-31")],
        fields=fields,
    )
    assert _find_field(uncertain, "discount_end_date").status == "needs_review"

    inconsistent = compare_billing_setup(
        [_discount_row(percent="0", discount_end=None)],
        [_discount_row(percent="0", discount_end="2025-03-31")],
        fields=fields,
    )
    assert _find_field(inconsistent, "discount_end_date").status == "needs_review"


# ---------- Billing frequency ----------


def test_matching_frequency_passes():
    assert compare_billing_setup(
        [billing_row(billing_frequency="monthly")],
        [billing_row(billing_frequency="monthly")],
        fields=("quantity", "unit_price", "billing_frequency"),
    ) == []


def test_wrong_frequency_is_reported():
    results = compare_billing_setup(
        [billing_row(billing_frequency="monthly")],
        [billing_row(billing_frequency="quarterly")],
        fields=("quantity", "unit_price", "billing_frequency"),
    )
    frequency = _find_field(results, "billing_frequency")

    assert frequency.status == "mismatch"
    assert frequency.expected == "monthly"
    assert frequency.actual == "quarterly"


@pytest.mark.parametrize("actual_freq", [None, "fortnightly"])
def test_missing_or_unsupported_frequency_requires_review(actual_freq):
    results = compare_billing_setup(
        [billing_row(billing_frequency="monthly")],
        [billing_row(billing_frequency=actual_freq)],
        fields=("quantity", "unit_price", "billing_frequency"),
    )
    frequency = _find_field(results, "billing_frequency")

    assert frequency.status == "needs_review"
    assert frequency.actual == actual_freq


def test_absent_frequency_does_not_silently_pass():
    results = compare_billing_setup(
        [billing_row()],
        [billing_row()],
        fields=("quantity", "unit_price", "billing_frequency"),
    )
    frequency = _find_field(results, "billing_frequency")

    assert frequency.status == "needs_review"


# ---------- Currency ----------


def test_default_fields_remain_quantity_and_unit_price():
    assert DEFAULT_FIELDS == ("quantity", "unit_price")


def test_matching_currency_passes_case_insensitively():
    assert compare_billing_setup(
        [billing_row(currency="USD")],
        [billing_row(currency=" usd ")],
        fields=("quantity", "unit_price", "currency"),
    ) == []


def test_differing_supported_currencies_report_mismatch():
    results = compare_billing_setup(
        [billing_row(currency="USD")],
        [billing_row(currency="EUR")],
        fields=("currency",),
    )
    curr = _find_field(results, "currency")

    assert curr.status == "mismatch"
    assert curr.expected == "USD"
    assert curr.actual == "EUR"


@pytest.mark.parametrize("bad_currency", [None, "", "   ", "GBP", 123])
def test_missing_or_unsupported_currency_requires_review(bad_currency):
    results = compare_billing_setup(
        [billing_row(currency="USD")],
        [billing_row(currency=bad_currency)],
        fields=("currency",),
    )
    curr = _find_field(results, "currency")

    assert curr.status == "needs_review"
    assert curr.expected == "USD"
