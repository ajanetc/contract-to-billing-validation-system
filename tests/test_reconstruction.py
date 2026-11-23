import copy
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from contract_billing.reconstruction import reconstruct_family


def get_document(document_id):
    path = Path(__file__).resolve().parents[1] / "data" / "answer_key.json"

    with path.open(encoding="utf-8") as file:
        answer_key = json.load(file)

    return next(
        doc for doc in answer_key["documents"]
        if doc["doc_id"] == document_id
    )


def test_amendment_preserves_history_and_inherits_discount():
    order = get_document("OF-2025-0002")
    amendment = get_document("AMD-0002-01")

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
    order = copy.deepcopy(get_document("OF-2025-0004"))
    items = order["fields"]["line_items"]

    index = next(
        i for i, item in enumerate(items)
        if item["sku"] == "SSO-ADD"
    )

    # Create a case with zero in the key but no supporting evidence.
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
    order = get_document("OF-2025-0001")
    amendment = get_document("AMD-0001-01")
    renewal = get_document("RNW-0001-01")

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
    order = get_document("OF-2026-0010")
    termination = get_document("TRM-0010-01")

    terms = reconstruct_family([order, termination])

    assert terms
    assert all(term.end_date <= date(2027, 1, 14) for term in terms)
    assert max(term.end_date for term in terms) == date(2027, 1, 14)