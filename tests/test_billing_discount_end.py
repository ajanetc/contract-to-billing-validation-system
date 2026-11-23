from datetime import date

from contract_billing.billing.comparison import compare_billing_setup


CHECKED_FIELDS = ("discount_percent", "discount_end_date")


def row(percent="10", discount_end="2025-03-31"):
    return {
        "family_id": "F001",
        "sku": "SKU-1",
        "discount_percent": percent,
        "discount_end_date": discount_end,
        "start_date": "2025-01-01",
        "end_date": "2025-12-31",
    }


def find_end_result(results):
    return next(
        result for result in results
        if result.field == "discount_end_date"
    )


def test_matching_discount_end_date_passes():
    results = compare_billing_setup(
        [row()],
        [row()],
        fields=CHECKED_FIELDS,
    )

    assert results == []


def test_discount_running_too_long_is_reported():
    results = compare_billing_setup(
        [row(discount_end="2025-03-31")],
        [row(discount_end="2025-06-30")],
        fields=CHECKED_FIELDS,
    )

    end = find_end_result(results)
    assert end.status == "mismatch"
    assert end.expected == date(2025, 3, 31)
    assert end.actual == date(2025, 6, 30)


def test_missing_end_date_for_positive_discount_requires_review():
    results = compare_billing_setup(
        [row(discount_end=None)],
        [row(discount_end="2025-03-31")],
        fields=CHECKED_FIELDS,
    )

    end = find_end_result(results)
    assert end.status == "needs_review"
    assert end.expected is None


def test_zero_discounts_do_not_need_end_dates():
    results = compare_billing_setup(
        [row(percent="0", discount_end=None)],
        [row(percent="0", discount_end=None)],
        fields=CHECKED_FIELDS,
    )

    assert results == []


def test_missing_discount_does_not_require_a_zero_side_end_date():
    results = compare_billing_setup(
        [row(percent="10", discount_end="2025-03-31")],
        [row(percent="0", discount_end=None)],
        fields=CHECKED_FIELDS,
    )

    assert any(
        result.field == "discount_percent" and result.status == "mismatch"
        for result in results
    )
    assert not any(result.field == "discount_end_date" for result in results)


def test_unknown_discount_makes_end_date_uncertain():
    results = compare_billing_setup(
        [row(percent=None, discount_end=None)],
        [row(percent="10", discount_end="2025-03-31")],
        fields=CHECKED_FIELDS,
    )

    end = find_end_result(results)
    assert end.status == "needs_review"


def test_end_date_attached_to_zero_discount_requires_review():
    results = compare_billing_setup(
        [row(percent="0", discount_end=None)],
        [row(percent="0", discount_end="2025-03-31")],
        fields=CHECKED_FIELDS,
    )

    end = find_end_result(results)
    assert end.status == "needs_review"