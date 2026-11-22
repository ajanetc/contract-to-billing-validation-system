import json

import pytest
from pydantic import ValidationError

from contract_billing.validate_extraction import validate_saved_extraction


def evidence(value, quote, page=1):
    return {"value": value, "quote": quote, "page": page}


VALID_DOCUMENT = {
    "document_type": evidence("termination", "Termination"),
    "language": "en",
    "customer_name": evidence("Example Customer", "Example Customer"),
    "document_number": evidence("TRM-001", "TRM-001"),
    "references_document": evidence("OF-001", "OF-001"),
    "effective_date": evidence("2026-01-01", "January 1, 2026"),
    "currency": evidence("USD", "USD"),
    "termination_date": evidence("2026-02-01", "February 1, 2026"),
}


def saved_response(text, stop_reason="end_turn"):
    return {
        "response": {
            "stop_reason": stop_reason,
            "content": [{"type": "text", "text": text}],
        }
    }


def test_valid_response_is_accepted():
    result = saved_response(json.dumps(VALID_DOCUMENT))

    extracted = validate_saved_extraction(result)

    assert extracted.document_number.value == "TRM-001"


def test_malformed_json_is_rejected():
    result = saved_response("{not valid json")

    with pytest.raises(json.JSONDecodeError):
        validate_saved_extraction(result)


def test_incomplete_response_is_rejected():
    result = saved_response(json.dumps(VALID_DOCUMENT), stop_reason="max_tokens")

    with pytest.raises(ValueError, match="did not finish normally"):
        validate_saved_extraction(result)


def test_missing_required_value_is_rejected():
    document = dict(VALID_DOCUMENT)
    document["customer_name"] = None
    result = saved_response(json.dumps(document))

    with pytest.raises(ValidationError):
        validate_saved_extraction(result)

def test_json_inside_code_fence_is_accepted():
    text = "```json\n" + json.dumps(VALID_DOCUMENT) + "\n```"

    extracted = validate_saved_extraction(saved_response(text))

    assert extracted.document_number.value == "TRM-001"


def test_commentary_around_code_fence_is_rejected():
    text = "Here is the result:\n```json\n" + json.dumps(VALID_DOCUMENT) + "\n```"

    with pytest.raises(json.JSONDecodeError):
        validate_saved_extraction(saved_response(text))