import json
from decimal import Decimal

import pytest

from contract_billing.validate_extraction import (
    parse_saved_extraction,
    validate_saved_extraction,
)


def evidence(value):
    return {"value": value, "quote": "example", "page": 1}


def example_document(discount=None):
    return {
        "document_type": evidence("order_form"),
        "language": "en",
        "customer_name": evidence("Example Co"),
        "document_number": evidence("OF-1"),
        "effective_date": evidence("2026-01-01"),
        "service_start_date": evidence("2026-01-01"),
        "term_end_date": evidence("2026-12-31"),
        "billing_frequency": evidence("monthly"),
        "currency": evidence("USD"),
        "line_items": [
            {
                "sku": evidence("API-10K"),
                "description": evidence("API access"),
                "quantity": evidence(5),
                "unit_price": evidence("456.00"),
                "discount_percent": discount,
                "discount_months": None,
            }
        ],
    }


def saved_response(document, stop_reason="end_turn", fenced=False):
    text = json.dumps(document)

    if fenced:
        text = "```json\n" + text + "\n```"

    return {
        "response": {
            "stop_reason": stop_reason,
            "content": [{"type": "text", "text": text}],
        }
    }


def test_partial_extraction_can_be_parsed_without_assuming_zero():
    extracted = parse_saved_extraction(saved_response(example_document()))

    assert extracted.line_items[0].unit_price.value == Decimal("456.00")
    assert extracted.line_items[0].discount_percent is None


def test_existing_billing_conversion_still_blocks_unknown_discount():
    result = saved_response(example_document())

    with pytest.raises(ValueError, match="discount is unknown"):
        validate_saved_extraction(result)


def test_explicit_zero_can_still_pass_conversion():
    result = saved_response(example_document(discount=evidence("0")))

    extracted = validate_saved_extraction(result)

    assert extracted.to_contract_document().line_items[0].discount_percent == 0


def test_incomplete_response_is_rejected():
    result = saved_response(example_document(), stop_reason="max_tokens")

    with pytest.raises(ValueError, match="did not finish normally"):
        parse_saved_extraction(result)


def test_fenced_json_can_be_parsed():
    result = saved_response(example_document(), fenced=True)

    extracted = parse_saved_extraction(result)

    assert extracted.document_number.value == "OF-1"