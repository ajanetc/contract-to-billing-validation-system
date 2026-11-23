from datetime import date

import pytest

from contract_billing.billing.comparison import compare_billing_setup


def row(
    unit_price="100.00",
    start_date="2025-01-01",
    end_date="2025-12-31",
):
    return {
        "family_id": "F001",
        "sku": "SKU-1",
        "quantity": 5,
        "unit_price": unit_price,
        "start_date": start_date,
        "end_date": end_date,
    }


def test_overlapping_setup_rows_require_review():
    expected = [row()]
    configured = [
        row(),
        row(start_date="2025-06-01"),
    ]

    results = compare_billing_setup(expected, configured)

    review = next(result for result in results if result.field == "coverage")
    assert review.status == "needs_review"
    assert review.start_date == date(2025, 6, 1)
    assert review.end_date == date(2025, 12, 31)


def test_extra_configured_period_is_reported():
    expected = [row()]
    configured = [row(end_date="2026-01-31")]

    results = compare_billing_setup(expected, configured)

    extra = next(result for result in results if result.field == "coverage")
    assert extra.status == "mismatch"
    assert extra.expected == "missing"
    assert extra.actual == "present"
    assert extra.start_date == date(2026, 1, 1)
    assert extra.end_date == date(2026, 1, 31)


def test_amended_price_is_compared_only_from_effective_date():
    expected = [
        row(unit_price="100.00", end_date="2025-06-30"),
        row(unit_price="150.00", start_date="2025-07-01"),
    ]
    configured = [row(unit_price="100.00")]

    results = compare_billing_setup(expected, configured)

    price_results = [
        result for result in results if result.field == "unit_price"
    ]
    assert len(price_results) == 1
    assert price_results[0].start_date == date(2025, 7, 1)
    assert price_results[0].end_date == date(2025, 12, 31)


def test_unknown_configured_price_requires_review():
    expected = [row()]
    configured = [row(unit_price=None)]

    results = compare_billing_setup(expected, configured)

    price = next(result for result in results if result.field == "unit_price")
    assert price.status == "needs_review"
    assert price.actual is None


def test_float_price_is_rejected():
    with pytest.raises(ValueError, match="Floats"):
        compare_billing_setup(
            [row(unit_price=100.0)],
            [row(unit_price="100.00")],
        )