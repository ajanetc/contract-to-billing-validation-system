"""Tests for contract family term reconstruction and safety guards."""

from datetime import date
from decimal import Decimal

import pytest

from contract_billing.reconstruction import reconstruct_family

from conftest import answer_key_document, answer_key_family


def test_amendment_preserves_history_and_inherits_discount():
    order = answer_key_document("OF-2025-0002")
    amendment = answer_key_document("AMD-0002-01")

    terms = reconstruct_family([order, amendment])
    core = sorted(
        (term for term in terms if term.sku == "PLT-CORE"),
        key=lambda term: term.start_date,
    )

    assert len(core) == 2
    before, after = core

    assert (before.start_date, before.end_date) == (
        date(2025, 8, 1),
        date(2025, 10, 31),
    )
    assert (after.start_date, after.end_date) == (
        date(2025, 11, 1),
        date(2026, 7, 31),
    )
    assert before.unit_price.value == Decimal("1650.00")
    assert after.unit_price.value == Decimal("1485.00")
    assert after.unit_price.source_document == "AMD-0002-01"

    assert before.discount_percent.value == Decimal("5")
    assert after.discount_percent.value == Decimal("5")
    assert after.discount_percent.status == "inherited"
    assert after.discount_percent.source_document == "OF-2025-0002"
    assert after.discount_percent.quote
    assert after.discount_percent.page


def test_unsupported_zero_remains_unknown():
    order = answer_key_document("OF-2025-0004")
    items = order["fields"]["line_items"]

    index = next(
        i for i, item in enumerate(items)
        if item["sku"] == "SSO-ADD"
    )

    items[index]["discount_percent"] = "0"
    field = f"line_items[{index}].discount_percent"
    order["evidence"] = [
        item for item in order["evidence"]
        if item["field"] != field
    ]

    terms = reconstruct_family([order])
    sso = next(term for term in terms if term.sku == "SSO-ADD")

    assert sso.discount_percent.status == "unknown"
    assert sso.discount_percent.value is None


def test_renewal_starts_a_new_term_after_the_original():
    order = answer_key_document("OF-2025-0001")
    amendment = answer_key_document("AMD-0001-01")
    renewal = answer_key_document("RNW-0001-01")

    terms = reconstruct_family([renewal, amendment, order])
    seats = sorted(
        (term for term in terms if term.sku == "SEAT-PRO"),
        key=lambda term: term.start_date,
    )

    assert len(seats) == 3
    assert seats[0].start_date == date(2025, 4, 15)
    assert seats[0].end_date == date(2026, 6, 27)
    assert seats[1].start_date == date(2026, 6, 28)
    assert seats[1].end_date == date(2027, 4, 14)
    assert seats[2].start_date == date(2027, 4, 15)
    assert seats[2].end_date == date(2028, 4, 14)
    assert seats[2].unit_price.value == Decimal("66.88")
    assert seats[2].unit_price.source_document == "RNW-0001-01"


def test_termination_uses_termination_date_not_notice_date():
    order = answer_key_document("OF-2026-0010")
    termination = answer_key_document("TRM-0010-01")

    terms = reconstruct_family([order, termination])

    assert terms
    assert all(term.end_date <= date(2027, 1, 14) for term in terms)
    assert max(term.end_date for term in terms) == date(2027, 1, 14)


def test_amendment_can_add_a_product_without_assuming_a_discount():
    family = answer_key_family("F005")
    order = next(
        doc for doc in family
        if doc["fields"]["document_type"] == "order_form"
    )
    amendment = next(
        doc for doc in family
        if doc["fields"]["document_type"] == "amendment"
        and any(
            item["sku"] == "SSO-ADD"
            for item in doc["fields"]["line_items"]
        )
    )

    assert all(
        item["sku"] != "SSO-ADD"
        for item in order["fields"]["line_items"]
    )

    items = amendment["fields"]["line_items"]
    index = next(
        i for i, item in enumerate(items)
        if item["sku"] == "SSO-ADD"
    )

    items[index]["discount_percent"] = "0"
    discount_field = f"line_items[{index}].discount_percent"
    amendment["evidence"] = [
        entry for entry in amendment["evidence"]
        if entry["field"] != discount_field
    ]

    terms = reconstruct_family([order, amendment])
    added = next(term for term in terms if term.sku == "SSO-ADD")

    assert added.start_date == date.fromisoformat(
        amendment["fields"]["effective_date"]
    )
    assert added.end_date == date.fromisoformat(
        order["fields"]["term_end_date"]
    )
    assert added.quantity.value == items[index]["quantity"]
    assert added.unit_price.value == Decimal(items[index]["unit_price"])
    assert added.unit_price.source_document == amendment["doc_id"]
    assert added.discount_percent.status == "unknown"
    assert added.discount_percent.value is None


def test_amendment_date_without_evidence_is_rejected():
    order = answer_key_document("OF-2025-0002")
    amendment = answer_key_document("AMD-0002-01")

    amendment["evidence"] = [
        entry for entry in amendment["evidence"]
        if entry["field"] != "effective_date"
    ]

    with pytest.raises(ValueError, match="evidence"):
        reconstruct_family([order, amendment])


def test_amendment_discount_duration_is_not_silently_ignored():
    order = answer_key_document("OF-2025-0002")
    amendment = answer_key_document("AMD-0002-01")

    amendment["fields"]["line_items"][0]["discount_months"] = 3

    with pytest.raises(ValueError, match="discount"):
        reconstruct_family([order, amendment])
