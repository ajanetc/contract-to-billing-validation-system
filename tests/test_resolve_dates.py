from datetime import date

import pytest

from contract_billing.resolve_dates import resolve_service_start
from contract_billing.schemas import Evidenced, ExtractedDocument


def evidence(value, quote="example quote"):
    return {"value": value, "quote": quote, "page": 1}


def relative_document():
    return ExtractedDocument.model_validate(
        {
            "document_type": evidence("order_form"),
            "language": "en",
            "customer_name": evidence("Example Co"),
            "document_number": evidence("OF-001"),
            "effective_date": evidence("2025-03-01", "March 1, 2025"),
            "service_start_date": None,
            "relative_service_start_days": evidence(
                45, "forty-five days after the Effective Date"
            ),
            "term_end_date": evidence("2027-04-14"),
            "billing_frequency": evidence("monthly"),
            "currency": evidence("USD"),
            "line_items": [
                {
                    "sku": evidence("SEAT"),
                    "description": evidence("User seat"),
                    "quantity": evidence(5),
                    "unit_price": evidence("62.50"),
                    "discount_percent": evidence("0", "No discount"),
                }
            ],
        }
    )


def evidence_model(value):
    return Evidenced[int](value=value, quote="example", page=1)


def date_evidence_model():
    return Evidenced[date](
        value=date(2025, 4, 15), quote="example", page=1
    )


def test_resolves_days_after_effective_date():
    original = relative_document()
    resolved = resolve_service_start(original)

    assert resolved.service_start_date.value == date(2025, 4, 15)
    assert original.service_start_date is None
    assert resolved.relative_service_start_days.value == 45
    assert resolved.to_contract_document().service_start_date == date(2025, 4, 15)


def test_retains_relative_clause_as_evidence():
    resolved = resolve_service_start(relative_document())

    assert (
        resolved.service_start_date.quote
        == "forty-five days after the Effective Date"
    )
    assert resolved.effective_date.quote == "March 1, 2025"


def test_rejects_negative_offset():
    document = relative_document().model_copy(
        update={"relative_service_start_days": evidence_model(-1)}
    )

    with pytest.raises(ValueError, match="cannot be negative"):
        resolve_service_start(document)


def test_rejects_direct_and_relative_dates_together():
    document = relative_document().model_copy(
        update={"service_start_date": date_evidence_model()}
    )

    with pytest.raises(ValueError, match="Both a direct and a relative"):
        resolve_service_start(document)


def test_validator_resolves_relative_date():
    from contract_billing.validate_extraction import validate_saved_extraction

    response = {
        "response": {
            "stop_reason": "end_turn",
            "content": [
                {
                    "type": "text",
                    "text": relative_document().model_dump_json(),
                }
            ],
        }
    }

    resolved = validate_saved_extraction(response)

    assert resolved.service_start_date.value == date(2025, 4, 15)


def test_derived_date_is_labeled_and_quote_not_counted_twice():
    from contract_billing.check_evidence import check_document_evidence
    from contract_billing.evaluate_extraction import score_header_fields

    resolved = resolve_service_start(relative_document())
    answer = resolved.to_contract_document().model_dump(mode="json")

    scores = score_header_fields(resolved, answer)
    service_score = next(
        score for score in scores if score["field"] == "service_start_date"
    )

    pages = [
        {
            "page": 1,
            "text": (
                "example quote March 1, 2025 "
                "forty-five days after the Effective Date"
            ),
        }
    ]
    checks = check_document_evidence(resolved, pages)
    checked_fields = {check["field"] for check in checks}

    assert service_score["source"] == "derived"
    assert "effective_date" in checked_fields
    assert "relative_service_start_days" in checked_fields
    assert "service_start_date" not in checked_fields