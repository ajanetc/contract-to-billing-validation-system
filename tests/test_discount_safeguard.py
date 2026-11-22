import pytest

from contract_billing.schemas import ExtractedDocument


def evidence(value):
    return {"value": value, "quote": "example", "page": 1}


def document(document_type="order_form", discount=None, discount_months=None):
    return ExtractedDocument.model_validate(
        {
            "document_type": evidence(document_type),
            "language": "en",
            "customer_name": evidence("Example Co"),
            "document_number": evidence("DOC-001"),
            "references_document": (
                evidence("OF-001") if document_type == "amendment" else None
            ),
            "effective_date": evidence("2026-01-01"),
            "service_start_date": evidence("2026-01-01"),
            "term_end_date": evidence("2026-12-31"),
            "billing_frequency": evidence("monthly"),
            "currency": evidence("USD"),
            "line_items": [
                {
                    "sku": evidence("SEAT"),
                    "description": evidence("User seat"),
                    "quantity": evidence(5),
                    "unit_price": evidence("62.50"),
                    "discount_percent": discount,
                    "discount_months": discount_months,
                }
            ],
        }
    )


def test_order_form_with_unknown_discount_is_blocked():
    with pytest.raises(ValueError, match="discount is unknown"):
        document().to_contract_document()


def test_order_form_with_explicit_zero_can_convert():
    converted = document(discount=evidence("0")).to_contract_document()

    assert converted.line_items[0].discount_percent == 0


def test_amendment_without_discount_can_convert():
    converted = document(document_type="amendment").to_contract_document()

    assert converted.document_type.value == "amendment"


def test_amendment_discount_change_is_blocked():
    with pytest.raises(ValueError, match="discount changes"):
        document(
            document_type="amendment",
            discount=evidence("10"),
        ).to_contract_document()