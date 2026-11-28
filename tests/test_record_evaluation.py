from contract_billing.record_evaluation import (
    score_line_items,
    score_one_time_charges,
)
from contract_billing.schemas import ExtractedLineItem, ExtractedOneTimeCharge


def evidence(value):
    return {"value": value, "quote": "example", "page": 1}


def line_item(sku="SEAT"):
    return ExtractedLineItem.model_validate(
        {
            "sku": evidence(sku),
            "description": evidence("User seat"),
            "quantity": evidence(5),
            "unit_price": evidence("456.0"),
            "discount_percent": None,
            "discount_months": None,
        }
    )


def expected_line(sku="SEAT"):
    return {
        "sku": sku,
        "description": "User seat",
        "quantity": 5,
        "unit_price": "456.00",
        "discount_percent": "0",
        "discount_months": None,
    }


def status_for(result, field):
    return next(
        score["status"]
        for score in result["field_scores"]
        if score["field"] == field
    )


def test_money_formats_compare_as_equal():
    result = score_line_items([line_item()], [expected_line()])

    assert status_for(result, "unit_price") == "correct"


def test_missing_discount_is_not_assumed_to_be_zero():
    result = score_line_items([line_item()], [expected_line()])

    assert status_for(result, "discount_percent") == "missing"


def test_missing_and_unexpected_skus_are_reported():
    result = score_line_items(
        [line_item("OTHER")],
        [expected_line("SEAT")],
    )

    assert result["missing_records"] == ["SEAT"]
    assert result["unexpected_records"] == ["OTHER"]


def test_duplicate_sku_is_marked_ambiguous_and_penalizes_expected_fields():
    result = score_line_items(
        [line_item(), line_item()],
        [expected_line()],
    )

    assert result["ambiguous_records"] == ["SEAT"]
    assert result["unexpected_records"] == []
    assert [
        (s["field"], s["status"], s["predicted"])
        for s in result["field_scores"]
    ] == [
        ("sku", "incorrect", "<ambiguous>"),
        ("description", "incorrect", "<ambiguous>"),
        ("quantity", "incorrect", "<ambiguous>"),
        ("unit_price", "incorrect", "<ambiguous>"),
        ("discount_percent", "incorrect", "<ambiguous>"),
        ("discount_months", "not_applicable", None),
    ]


def test_duplicate_unexpected_sku_stays_out_of_field_scores():
    result = score_line_items(
        [line_item("FAKE"), line_item("FAKE")],
        [expected_line("SEAT")],
    )

    assert result["unexpected_records"] == ["FAKE"]
    assert result["missing_records"] == ["SEAT"]
    assert result["ambiguous_records"] == []
    assert {s["record"] for s in result["field_scores"]} == {"SEAT"}


def test_one_time_charge_amount():
    charge = ExtractedOneTimeCharge.model_validate(
        {
            "kind": evidence("fee"),
            "description": evidence("Onboarding fee"),
            "amount": evidence("1500.0"),
        }
    )
    answer = [
        {
            "kind": "fee",
            "description": "Onboarding fee",
            "amount": "1500.00",
        }
    ]

    result = score_one_time_charges([charge], answer)

    assert status_for(result, "amount") == "correct"