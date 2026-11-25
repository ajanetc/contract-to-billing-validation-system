from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from contract_billing.schemas import (
    BillingOneTimeItem,
    BillingSetupRow,
    ContractDocument,
    ExtractedDocument,
    ExtractedLineItem,
    ExtractedOneTimeCharge,
    LineItem,
    OneTimeCharge,
)

from conftest import ev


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


def _extracted_for_safeguard(
    document_type="order_form", discount=None, discount_months=None
):
    return ExtractedDocument.model_validate(
        {
            "document_type": ev(document_type),
            "language": "en",
            "customer_name": ev("Example Co"),
            "document_number": ev("DOC-001"),
            "references_document": (
                ev("OF-001") if document_type == "amendment" else None
            ),
            "effective_date": ev("2026-01-01"),
            "service_start_date": ev("2026-01-01"),
            "term_end_date": ev("2026-12-31"),
            "billing_frequency": ev("monthly"),
            "currency": ev("USD"),
            "line_items": [
                {
                    "sku": ev("SEAT"),
                    "description": ev("User seat"),
                    "quantity": ev(5),
                    "unit_price": ev("62.50"),
                    "discount_percent": discount,
                    "discount_months": discount_months,
                }
            ],
        }
    )


def test_order_form_with_unknown_discount_is_blocked():
    with pytest.raises(ValueError, match="discount is unknown"):
        _extracted_for_safeguard().to_contract_document()


def test_order_form_with_explicit_zero_can_convert():
    converted = _extracted_for_safeguard(
        discount=ev("0")
    ).to_contract_document()
    assert converted.line_items[0].discount_percent == 0


def test_amendment_without_discount_can_convert():
    converted = _extracted_for_safeguard(
        document_type="amendment"
    ).to_contract_document()
    assert converted.document_type.value == "amendment"


def test_amendment_discount_change_is_blocked():
    with pytest.raises(ValueError, match="discount changes"):
        _extracted_for_safeguard(
            document_type="amendment",
            discount=ev("10"),
        ).to_contract_document()


@pytest.mark.parametrize("bad_money", [10.5, 19.99, True, "10.005", Decimal("10.005")])
def test_schemas_reject_float_bool_and_sub_cent_across_entry_points(bad_money):
    with pytest.raises(ValidationError):
        LineItem(sku="X", description="x", quantity=1, unit_price=bad_money)
    with pytest.raises(ValidationError):
        OneTimeCharge(kind="fee", amount=bad_money, description="Onboarding")
    with pytest.raises(ValidationError):
        BillingSetupRow(
            setup_id="S1",
            family_id="F1",
            customer_name="Acme",
            sku="X",
            quantity=1,
            unit_price=bad_money,
            discount_percent="0",
            discount_end_date=None,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            billing_frequency="monthly",
            currency="USD",
        )
    with pytest.raises(ValidationError):
        BillingOneTimeItem(
            item_id="T1",
            family_id="F1",
            kind="fee",
            amount=bad_money,
            charge_date=date(2026, 1, 1),
            description="Fee",
            currency="USD",
        )
    with pytest.raises(ValidationError):
        ExtractedLineItem(
            sku=ev("X"),
            description=ev("x"),
            quantity=ev(1),
            unit_price=ev(bad_money),
        )
    with pytest.raises(ValidationError):
        ExtractedOneTimeCharge(
            kind=ev("fee"),
            amount=ev(bad_money),
            description=ev("Fee"),
        )


@pytest.mark.parametrize("bad_discount", [10.0, True, "100", "-1"])
def test_schemas_reject_float_bool_and_out_of_range_discounts(bad_discount):
    with pytest.raises(ValidationError):
        LineItem(
            sku="X",
            description="x",
            quantity=1,
            unit_price="10.00",
            discount_percent=bad_discount,
        )
    with pytest.raises(ValidationError):
        ExtractedLineItem(
            sku=ev("X"),
            description=ev("x"),
            quantity=ev(1),
            unit_price=ev("10.00"),
            discount_percent=ev(bad_discount),
        )
