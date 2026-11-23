import json
from datetime import date
from pathlib import Path

import pytest

from contract_billing.reconstruction import reconstruct_family


def order_with_full_term_quote():
    path = Path(__file__).resolve().parents[1] / "data" / "answer_key.json"

    with path.open(encoding="utf-8") as file:
        answer_key = json.load(file)

    order = next(
        doc for doc in answer_key["documents"]
        if doc["doc_id"] == "OF-2025-0002"
    )

    # In memory only, use the complete wording we saw in the PDF.
    discount_evidence = next(
        entry for entry in order["evidence"]
        if entry["field"] == "line_items[0].discount_percent"
    )
    discount_evidence["text"] = "5% for the full term"

    return order


def discount_end(order):
    terms = reconstruct_family([order])
    core = next(term for term in terms if term.sku == "PLT-CORE")
    return core.discount_end_date


def test_full_term_discount_uses_evidenced_term_end():
    end = discount_end(order_with_full_term_quote())

    assert end.value == date(2026, 7, 31)
    assert end.status == "derived"

    source_fields = {source.field for source in end.sources}
    assert "line_items[0].discount_percent" in source_fields
    assert "term_end_date" in source_fields


@pytest.mark.parametrize("end_quote", [None, "July 30, 2026"])
def test_missing_or_mismatched_term_end_remains_unknown(end_quote):
    order = order_with_full_term_quote()

    if end_quote is None:
        order["evidence"] = [
            entry for entry in order["evidence"]
            if entry["field"] != "term_end_date"
        ]
    else:
        entry = next(
            entry for entry in order["evidence"]
            if entry["field"] == "term_end_date"
        )
        entry["text"] = end_quote

    end = discount_end(order)

    assert end.value is None
    assert end.status == "unknown"


def test_conflicting_duration_evidence_remains_unknown():
    order = order_with_full_term_quote()

    # This conflicting evidence is invented for the test; it isn't a claim
    # about the real document.
    order["evidence"].append({
        "field": "line_items[0].discount_months",
        "text": "for the first 3 months",
        "page": 2,
    })

    end = discount_end(order)

    assert end.value is None
    assert end.status == "unknown"