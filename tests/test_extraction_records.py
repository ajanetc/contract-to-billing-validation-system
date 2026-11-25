import pytest

from contract_billing.extraction_records import extraction_to_record
from contract_billing.schemas import ExtractedDocument


def evidence(value, quote):
    return {"value": value, "quote": quote, "page": 1}


def example_extraction():
    return ExtractedDocument.model_validate(
        {
            "document_type": evidence("order_form", "ORDER FORM"),
            "language": "en",
            "customer_name": evidence("Example Co", "Example Co"),
            "document_number": evidence("OF-1", "OF-1"),
            "effective_date": evidence("2026-01-01", "January 1, 2026"),
            "service_start_date": evidence("2026-01-01", "January 1, 2026"),
            "term_end_date": evidence("2026-12-31", "December 31, 2026"),
            "billing_frequency": evidence("monthly", "monthly"),
            "currency": evidence("USD", "USD"),
            "line_items": [
                {
                    "sku": evidence("API-10K", "API-10K"),
                    "description": evidence("API access", "API access"),
                    "quantity": evidence(5, "5 units"),
                    "unit_price": evidence("456.00", "$456.00"),
                    "discount_percent": None,
                    "discount_months": None,
                }
            ],
            "one_time_charges": [
                {
                    "kind": evidence("credit", "credit"),
                    "amount": evidence("250.00", "$250.00"),
                    "description": evidence(
                        "Service credit", "Service credit"
                    ),
                }
            ],
        }
    )


def test_values_and_evidence_are_preserved():
    record = extraction_to_record(example_extraction(), "OF-1", "F1")

    assert record["doc_id"] == "OF-1"
    assert record["family_id"] == "F1"
    assert record["fields"]["line_items"][0]["unit_price"] == "456.00"

    assert {
        "field": "line_items[0].unit_price",
        "text": "$456.00",
        "page": 1,
    } in record["evidence"]


def test_unknown_discount_is_not_converted_to_zero():
    record = extraction_to_record(example_extraction(), "OF-1", "F1")

    assert record["fields"]["line_items"][0]["discount_percent"] is None
    assert not any(
        entry["field"] == "line_items[0].discount_percent"
        for entry in record["evidence"]
    )


def test_credit_is_preserved_without_inventing_a_charge_date():
    record = extraction_to_record(example_extraction(), "OF-1", "F1")
    credit = record["fields"]["one_time_charges"][0]

    assert credit["kind"] == "credit"
    assert credit["amount"] == "250.00"
    assert "charge_date" not in credit


def test_document_number_mismatch_is_rejected():
    with pytest.raises(ValueError, match="document number"):
        extraction_to_record(example_extraction(), "OF-OTHER", "F1")


def test_missing_family_id_is_rejected():
    with pytest.raises(ValueError, match="Family ID"):
        extraction_to_record(example_extraction(), "OF-1", "")


def test_relative_start_is_not_silently_converted():
    data = example_extraction().model_dump(mode="json")
    data["service_start_date"] = None
    data["relative_service_start_days"] = evidence(
        30, "thirty days after the Effective Date"
    )
    extracted = ExtractedDocument.model_validate(data)

    with pytest.raises(ValueError, match="Relative service starts"):
        extraction_to_record(extracted, "OF-1", "F1")


def test_resolved_relative_start_preserves_offset_and_effective_evidence():
    from contract_billing.resolve_dates import resolve_service_start

    data = example_extraction().model_dump(mode="json")
    data["service_start_date"] = None
    data["relative_service_start_days"] = evidence(
        30, "thirty days after the Effective Date"
    )
    resolved = resolve_service_start(ExtractedDocument.model_validate(data))

    record = extraction_to_record(resolved, "OF-1", "F1")

    assert record["fields"]["service_start_date"] == "2026-01-31"
    assert record["fields"]["relative_service_start_days"] == 30
    assert {
        "field": "relative_service_start_days",
        "text": "thirty days after the Effective Date",
        "page": 1,
    } in record["evidence"]


def test_inconsistent_resolved_relative_start_is_rejected():
    data = example_extraction().model_dump(mode="json")
    data["relative_service_start_days"] = evidence(
        30, "thirty days after the Effective Date"
    )
    extracted = ExtractedDocument.model_validate(data)

    with pytest.raises(ValueError, match="does not match relative offset"):
        extraction_to_record(extracted, "OF-1", "F1")