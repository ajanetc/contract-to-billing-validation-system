from datetime import date
from decimal import Decimal

from contract_billing.billing.comparison import compare_billing_setup


def row(
    sku="SKU-1",
    quantity=5,
    unit_price="100.00",
    start_date="2025-01-01",
    end_date="2025-12-31",
):
    return {
        "family_id": "F001",
        "sku": sku,
        "quantity": quantity,
        "unit_price": unit_price,
        "start_date": start_date,
        "end_date": end_date,
    }


def test_correct_setup_passes_even_when_rows_are_reordered():
    expected = [
        row(sku="SKU-1"),
        row(sku="SKU-2", quantity=2, unit_price="50.00"),
    ]
    configured = [
        row(sku="SKU-2", quantity=2, unit_price="50.00"),
        row(sku="SKU-1"),
    ]

    assert compare_billing_setup(expected, configured) == []


def test_wrong_price_is_reported():
    expected = [row(unit_price="100.00")]
    configured = [row(unit_price="110.00")]

    results = compare_billing_setup(expected, configured)

    price = next(result for result in results if result.field == "unit_price")
    assert price.status == "mismatch"
    assert price.family_id == "F001"
    assert price.sku == "SKU-1"
    assert price.expected == Decimal("100.00")
    assert price.actual == Decimal("110.00")
    assert price.start_date == date(2025, 1, 1)
    assert price.end_date == date(2025, 12, 31)


def test_missing_start_period_is_reported():
    expected = [row(start_date="2025-01-01")]
    configured = [row(start_date="2025-02-01")]

    results = compare_billing_setup(expected, configured)

    missing = next(result for result in results if result.field == "coverage")
    assert missing.status == "mismatch"
    assert missing.expected == "present"
    assert missing.actual == "missing"
    assert missing.start_date == date(2025, 1, 1)
    assert missing.end_date == date(2025, 1, 31)


def test_unknown_expected_price_requires_review():
    expected = [row(unit_price=None)]
    configured = [row(unit_price="100.00")]

    results = compare_billing_setup(expected, configured)

    price = next(result for result in results if result.field == "unit_price")
    assert price.status == "needs_review"
    assert price.expected is None