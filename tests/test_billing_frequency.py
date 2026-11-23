from contract_billing.billing.comparison import compare_billing_setup


CHECKED_FIELDS = ("quantity", "unit_price", "billing_frequency")


def row(frequency="monthly"):
    return {
        "family_id": "F001",
        "sku": "SKU-1",
        "quantity": 5,
        "unit_price": "100.00",
        "billing_frequency": frequency,
        "start_date": "2025-01-01",
        "end_date": "2025-12-31",
    }


def test_matching_frequency_passes():
    results = compare_billing_setup(
        [row("monthly")],
        [row("monthly")],
        fields=CHECKED_FIELDS,
    )

    assert results == []


def test_wrong_frequency_is_reported():
    results = compare_billing_setup(
        [row("monthly")],
        [row("quarterly")],
        fields=CHECKED_FIELDS,
    )

    frequency = next(
        result for result in results
        if result.field == "billing_frequency"
    )
    assert frequency.status == "mismatch"
    assert frequency.expected == "monthly"
    assert frequency.actual == "quarterly"


def test_missing_frequency_requires_review():
    results = compare_billing_setup(
        [row("monthly")],
        [row(None)],
        fields=CHECKED_FIELDS,
    )

    frequency = next(
        result for result in results
        if result.field == "billing_frequency"
    )
    assert frequency.status == "needs_review"


def test_unsupported_frequency_requires_review():
    results = compare_billing_setup(
        [row("monthly")],
        [row("fortnightly")],
        fields=CHECKED_FIELDS,
    )

    frequency = next(
        result for result in results
        if result.field == "billing_frequency"
    )
    assert frequency.status == "needs_review"
    assert frequency.actual == "fortnightly"


def test_absent_frequency_does_not_silently_pass():
    expected = row()
    configured = row()
    del expected["billing_frequency"]
    del configured["billing_frequency"]

    results = compare_billing_setup(
        [expected],
        [configured],
        fields=CHECKED_FIELDS,
    )

    frequency = next(
        result for result in results
        if result.field == "billing_frequency"
    )
    assert frequency.status == "needs_review"