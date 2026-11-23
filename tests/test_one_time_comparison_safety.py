import pytest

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


def test_charge_date_on_period_start_is_included():
    configured = configured_credit()
    configured["charge_date"] = "2026-03-01"

    assert compare_one_time_items([expected_credit()], [configured]) == []


def test_charge_date_outside_period_is_not_matched():
    configured = configured_credit()
    configured["charge_date"] = "2026-04-01"

    results = compare_one_time_items([expected_credit()], [configured])

    assert len(results) == 2
    assert all(result.field == "coverage" for result in results)
    assert {(result.expected, result.actual) for result in results} == {
        ("present", "missing"),
        ("missing", "present"),
    }


def test_overlapping_expected_periods_require_review():
    first = expected_credit()
    second = expected_credit()
    second["period_start"] = "2026-03-15"
    second["period_end"] = "2026-04-30"

    results = compare_one_time_items(
        [first, second],
        [configured_credit()],
    )

    assert results
    assert all(result.status == "needs_review" for result in results)


def test_same_description_in_separate_periods_can_match():
    first_expected = expected_credit()
    second_expected = expected_credit()
    second_expected["period_start"] = "2026-04-01"
    second_expected["period_end"] = "2026-04-30"

    first_configured = configured_credit()
    second_configured = configured_credit()
    second_configured["item_id"] = "T0002"
    second_configured["charge_date"] = "2026-04-15"

    results = compare_one_time_items(
        [first_expected, second_expected],
        [first_configured, second_configured],
    )

    assert results == []


def test_different_currencies_are_reported():
    configured = configured_credit()
    configured["currency"] = "EUR"

    results = compare_one_time_items([expected_credit()], [configured])

    assert len(results) == 1
    assert results[0].field == "currency"
    assert results[0].status == "mismatch"


def test_different_descriptions_are_not_silently_matched():
    configured = configured_credit()
    configured["description"] = "Migration credit"

    results = compare_one_time_items([expected_credit()], [configured])

    assert len(results) == 2
    assert all(result.field == "coverage" for result in results)


@pytest.mark.parametrize("amount", ["-1200.00", 1200.00, None])
def test_invalid_configured_amount_is_rejected(amount):
    configured = configured_credit()
    configured["amount"] = amount

    with pytest.raises(ValueError):
        compare_one_time_items([expected_credit()], [configured])


def test_recurring_schedule_rows_are_skipped():
    recurring = {"charge_type": "recurring"}

    assert compare_one_time_items([recurring], []) == []