"""Mocked runner cache and review flow tests (uses FakeClient, not live API)."""

import json

from contract_billing.review_extraction import review_saved_extraction
from contract_billing.runner import run_extraction


def evidence(value, quote):
    return {"value": value, "quote": quote, "page": 1}


DOCUMENT = {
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
            "quantity": evidence(35, "35 units"),
            "unit_price": evidence("62.50", "$62.50"),
            "discount_percent": evidence("0", "No discount"),
        }
    ],
}

PAGES = [
    {
        "page": 1,
        "text": (
            "ORDER FORM Example Co OF-001 January 1, 2026 "
            "December 31, 2026 Monthly USD SEAT User seat "
            "35 units $62.50 No discount"
        ),
    }
]


class FakeResponse:
    def __init__(self, text):
        self.text = text

    def model_dump(self, mode):
        return {
            "stop_reason": "end_turn",
            "content": [{"type": "text", "text": self.text}],
            "usage": {"input_tokens": 100, "output_tokens": 50},
        }


class FakeMessages:
    def __init__(self, response_text):
        self.response_text = response_text
        self.calls = 0

    def create(self, **kwargs):
        self.calls += 1
        return FakeResponse(self.response_text)


class FakeClient:
    def __init__(self, response_text):
        self.messages = FakeMessages(response_text)


def test_saved_response_can_be_reviewed_and_reused(tmp_path):
    client = FakeClient(json.dumps(DOCUMENT))

    result, was_cached = run_extraction(
        client, PAGES, "OF-001", "A", "test-model", tmp_path
    )
    review = review_saved_extraction(result, PAGES)

    assert not was_cached
    assert review["validation_passed"]
    assert all(check["quote_found"] for check in review["evidence_checks"])

    cached_result, was_cached = run_extraction(
        client, PAGES, "OF-001", "A", "test-model", tmp_path
    )

    assert was_cached
    assert cached_result == result
    assert client.messages.calls == 1


def test_invalid_response_is_still_saved(tmp_path):
    client = FakeClient("not valid JSON")

    result, _ = run_extraction(
        client, PAGES, "OF-001", "A", "test-model", tmp_path
    )
    review = review_saved_extraction(result, PAGES)

    assert not review["validation_passed"]
    assert len(list(tmp_path.glob("*.json"))) == 1

    _, was_cached = run_extraction(
        client, PAGES, "OF-001", "A", "test-model", tmp_path
    )

    assert was_cached
    assert client.messages.calls == 1