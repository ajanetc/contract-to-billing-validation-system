import json

from contract_billing.review_extraction import review_saved_extraction


def evidence(value, quote):
    return {"value": value, "quote": quote, "page": 1}


def example_result():
    document = {
        "document_type": evidence("termination", "Termination"),
        "language": "en",
        "customer_name": evidence("Example Co", "Example Co"),
        "document_number": evidence("TRM-001", "TRM-001"),
        "references_document": evidence("OF-001", "OF-001"),
        "effective_date": evidence("2026-01-01", "January 1, 2026"),
        "currency": evidence("USD", "USD"),
        "termination_date": evidence("2026-02-01", "February 1, 2026"),
    }

    return {
        "response": {
            "stop_reason": "end_turn",
            "content": [{"type": "text", "text": json.dumps(document)}],
        }
    }


def test_valid_response_with_matching_evidence():
    pages = [
        {
            "page": 1,
            "text": (
                "Termination Example Co TRM-001 OF-001 "
                "January 1, 2026 USD February 1, 2026"
            ),
        }
    ]

    review = review_saved_extraction(example_result(), pages)

    assert review["validation_passed"]
    assert review["evidence_checks"]
    assert all(check["quote_found"] for check in review["evidence_checks"])


def test_valid_response_with_missing_quote():
    pages = [{"page": 1, "text": "Termination Example Co"}]

    review = review_saved_extraction(example_result(), pages)

    assert review["validation_passed"]
    assert any(not check["quote_found"] for check in review["evidence_checks"])


def test_invalid_response_is_reported():
    result = {
        "response": {
            "stop_reason": "end_turn",
            "content": [{"type": "text", "text": "not JSON"}],
        }
    }

    review = review_saved_extraction(result, [])

    assert not review["validation_passed"]
    assert not review["parse_passed"]
    assert not review["strict_conversion_passed"]
    assert review["validation_error"]
    assert review["evidence_checks"] == []


def test_unknown_discount_passes_parsing_but_fails_strict_conversion():
    document = {
        "document_type": evidence("order_form", "ORDER FORM"),
        "language": "en",
        "customer_name": evidence("Example Co", "Example Co"),
        "document_number": evidence("OF-001", "OF-001"),
        "effective_date": evidence("2026-01-01", "January 1, 2026"),
        "service_start_date": evidence("2026-01-01", "January 1, 2026"),
        "term_end_date": evidence("2026-12-31", "December 31, 2026"),
        "billing_frequency": evidence("monthly", "Monthly"),
        "currency": evidence("USD", "USD"),
        "line_items": [
            {
                "sku": evidence("SEAT", "SEAT"),
                "description": evidence("User seat", "User seat"),
                "quantity": evidence(5, "5 units"),
                "unit_price": evidence("62.50", "$62.50"),
                "discount_percent": None,
                "discount_months": None,
            }
        ],
    }
    result = {
        "response": {
            "stop_reason": "end_turn",
            "content": [{"type": "text", "text": json.dumps(document)}],
        }
    }
    pages = [
        {
            "page": 1,
            "text": (
                "ORDER FORM Example Co OF-001 January 1, 2026 December 31, 2026 "
                "Monthly USD SEAT User seat 5 units $62.50"
            ),
        }
    ]

    review = review_saved_extraction(result, pages)

    assert review["parse_passed"]
    assert review["parse_error"] is None
    assert not review["strict_conversion_passed"]
    assert "discount is unknown" in review["strict_conversion_error"]
    assert not review["validation_passed"]
    assert review["evidence_checks"]
    assert all(check["quote_found"] for check in review["evidence_checks"])