from decimal import Decimal

from contract_billing.billing.comparison import compare_billing_setup


CHECKED_FIELDS = ("discount_percent",)


def row(discount):
    return {
        "family_id": "F001",
        "sku": "SKU-1",
        "discount_percent": discount,
        "start_date": "2025-01-01",
        "end_date": "2025-12-31",
    }


def test_matching_explicit_zero_passes():
    results = compare_billing_setup(
        [row("0")],
        [row("0.00")],
        fields=CHECKED_FIELDS,
    )

    assert results == []


def test_missing_discount_is_reported():
    results = compare_billing_setup(
        [row("10")],
        [row("0")],
        fields=CHECKED_FIELDS,
    )

    discount = next(
        result for result in results
        if result.field == "discount_percent"
    )
    assert discount.status == "mismatch"
    assert discount.expected == Decimal("10")
    assert discount.actual == Decimal("0")


def test_unknown_expected_discount_requires_review():
    results = compare_billing_setup(
        [row(None)],
        [row("0")],
        fields=CHECKED_FIELDS,
    )

    discount = next(
        result for result in results
        if result.field == "discount_percent"
    )
    assert discount.status == "needs_review"
    assert discount.expected is None


def test_unknown_configured_discount_requires_review():
    results = compare_billing_setup(
        [row("10")],
        [row(None)],
        fields=CHECKED_FIELDS,
    )

    discount = next(
        result for result in results
        if result.field == "discount_percent"
    )
    assert discount.status == "needs_review"
    assert discount.actual is None


def test_equal_numeric_formats_pass():
    results = compare_billing_setup(
        [row("10.00")],
        [row("10")],
        fields=CHECKED_FIELDS,
    )

    assert results == []