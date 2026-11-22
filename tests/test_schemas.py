from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from contract_billing.schemas import ContractDocument, ExtractedDocument, LineItem


def _order(**kw):
    base = dict(document_type="order_form", language="en", customer_name="Acme Inc.", document_number="OF-2026-0001",
                effective_date=date(2026, 1, 1), service_start_date=date(2026, 1, 1), term_end_date=date(2026, 12, 31),
                billing_frequency="monthly", currency="USD",
                line_items=[LineItem(sku="SEAT-STD", description="Seat", quantity=10, unit_price=Decimal("35.00"))])
    base.update(kw)
    return ContractDocument(**base)


def test_valid_order_form():
    assert _order().line_items[0].unit_price == Decimal("35.00")


def test_order_form_needs_dates_and_lines():
    with pytest.raises(ValidationError):
        _order(service_start_date=None)
    with pytest.raises(ValidationError):
        _order(line_items=[])
    with pytest.raises(ValidationError):
        _order(term_end_date=date(2025, 12, 1))


def test_amendment_must_reference_order_form():
    with pytest.raises(ValidationError):
        ContractDocument(document_type="amendment", language="en", customer_name="Acme", document_number="AMD-1",
                         effective_date=date(2026, 7, 1), currency="USD")


def test_line_item_rejects_sub_cent_price_and_bad_discount():
    with pytest.raises(ValidationError):
        LineItem(sku="X", description="x", quantity=1, unit_price=Decimal("10.001"))
    with pytest.raises(ValidationError):
        LineItem(sku="X", description="x", quantity=1, unit_price=Decimal("10"), discount_percent=Decimal("100"))


def test_extracted_document_converts_and_validates():
    ev = lambda v, q=None: {"value": v, "quote": q or str(v), "page": 1}  # noqa: E731
    raw = {
        "document_type": ev("order_form", "ORDER FORM"), "language": "en",
        "customer_name": ev("Acme Inc."), "document_number": ev("OF-2026-0001"),
        "effective_date": ev("2026-01-01"), "service_start_date": ev("2026-01-01"),
        "term_end_date": ev("2026-12-31"), "billing_frequency": ev("monthly", "Monthly"),
        "currency": ev("USD"),
        "line_items": [{"sku": ev("SEAT-STD"), "description": ev("Seat"), "quantity": ev(10),
                        "unit_price": ev("35.00", "$35.00"), "discount_percent": ev("15", "15%")}],
    }
    doc = ExtractedDocument.model_validate(raw).to_contract_document()
    assert doc.line_items[0].discount_percent == Decimal("15")
    assert doc.term_end_date == date(2026, 12, 31)
