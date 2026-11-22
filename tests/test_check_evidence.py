from contract_billing.check_evidence import check_document_evidence
from contract_billing.schemas import ExtractedDocument


def evidenced(value, quote, page=1):
    return {"value": value, "quote": quote, "page": page}


def example_document():
    return ExtractedDocument.model_validate(
        {
            "document_type": evidenced("order_form", "ORDER FORM"),
            "language": "en",
            "customer_name": evidenced("Example Co", "Example Co"),
            "document_number": evidenced("OF-001", "OF-001"),
            "effective_date": evidenced("2026-01-01", "January 1, 2026"),
            "currency": evidenced("USD", "USD"),
            "line_items": [
                {
                    "sku": evidenced("SEAT", "SEAT", page=2),
                    "description": evidenced("User seat", "User seat", page=2),
                    "quantity": evidenced(35, "35 units", page=2),
                    "unit_price": evidenced("62.50", "$62.50", page=2),
                }
            ],
        }
    )


def test_checks_fields_and_nested_line_items():
    pages = [
        {
            "page": 1,
            "text": "ORDER FORM Example Co OF-001 January 1, 2026 USD",
        },
        {
            "page": 2,
            "text": "SEAT User seat 35 units $62.50",
        },
    ]

    checks = check_document_evidence(example_document(), pages)
    by_field = {check["field"]: check for check in checks}

    assert all(check["quote_found"] for check in checks)
    assert by_field["line_items[0].quantity"]["quote_found"]
    assert "language" not in by_field


def test_flags_quote_missing_from_stated_page():
    pages = [
        {
            "page": 1,
            "text": "ORDER FORM Example Co OF-001 January 1, 2026 USD",
        },
        {
            "page": 2,
            "text": "SEAT User seat $62.50",
        },
    ]

    checks = check_document_evidence(example_document(), pages)
    by_field = {check["field"]: check for check in checks}

    assert not by_field["line_items[0].quantity"]["quote_found"]