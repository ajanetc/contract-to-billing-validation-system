from contract_billing.billing.one_time_comparison import (
    compare_one_time_items,
)


def expected_credit():
    return {
        "family_id": "F001",
        "period_start": "2026-03-01",
        "period_end": "2026-03-31",
        "charge_type": "credit",
        "description": "Service credit",
        "amount": "-1200.00",
        "currency": "USD",
    }


def configured_credit():
    return {
        "item_id": "T0001",
        "family_id": "F001",
        "kind": "credit",
        "charge_date": "2026-03-19",
        "description": "Service credit",
        "amount": "1200.00",
        "currency": "USD",
    }


def test_matching_credit_passes():
    results = compare_one_time_items(
        [expected_credit()],
        [configured_credit()],
    )

    assert results == []


def test_missing_credit_is_reported():
    results = compare_one_time_items([expected_credit()], [])

    assert len(results) == 1
    assert results[0].field == "coverage"
    assert results[0].status == "mismatch"
    assert results[0].expected == "present"
    assert results[0].actual == "missing"


def test_wrong_credit_amount_is_reported():
    configured = configured_credit()
    configured["amount"] = "1000.00"

    results = compare_one_time_items([expected_credit()], [configured])

    assert len(results) == 1
    assert results[0].field == "amount"
    assert results[0].status == "mismatch"


def test_charge_date_on_period_end_is_included():
    configured = configured_credit()
    configured["charge_date"] = "2026-03-31"

    results = compare_one_time_items([expected_credit()], [configured])

    assert results == []


def test_duplicate_matching_credits_require_review():
    first = configured_credit()
    second = configured_credit()
    second["item_id"] = "T0002"

    results = compare_one_time_items([expected_credit()], [first, second])

    assert results
    assert all(result.status == "needs_review" for result in results)


def test_matching_fee_passes():
    expected = expected_credit()
    expected["charge_type"] = "fee"
    expected["description"] = "Onboarding fee"
    expected["amount"] = "750.00"

    configured = configured_credit()
    configured["kind"] = "fee"
    configured["description"] = "Onboarding fee"
    configured["amount"] = "750.00"

    results = compare_one_time_items([expected], [configured])

    assert results == []