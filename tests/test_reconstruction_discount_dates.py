import json
from datetime import date
from pathlib import Path

import pytest

from contract_billing.reconstruction import reconstruct_family


def get_document(document_id):
    path = Path(__file__).resolve().parents[1] / "data" / "answer_key.json"

    with path.open(encoding="utf-8") as file:
        answer_key = json.load(file)

    return next(
        doc for doc in answer_key["documents"]
        if doc["doc_id"] == document_id
    )


@pytest.mark.parametrize(
    ("sku", "expected_end", "duration_field"),
    [
        ("API-10K", date(2026, 7, 15), "line_items[0].discount_months"),
        ("PLT-CORE", date(2025, 10, 15), "line_items[1].discount_months"),
    ],
)
def test_discount_end_date_is_derived_with_sources(
    sku, expected_end, duration_field
):
    order = get_document("OF-2025-0004")

    terms = reconstruct_family([order])
    term = next(term for term in terms if term.sku == sku)

    assert term.discount_end_date.value == expected_end
    assert term.discount_end_date.status == "derived"

    source_fields = {
        source.field for source in term.discount_end_date.sources
    }
    assert "service_start_date" in source_fields
    assert duration_field in source_fields
    assert all(
        source.document_id == "OF-2025-0004"
        for source in term.discount_end_date.sources
    )


def test_discount_duration_without_evidence_remains_unknown():
    order = get_document("OF-2025-0004")
    order["evidence"] = [
        entry for entry in order["evidence"]
        if entry["field"] != "line_items[0].discount_months"
    ]

    terms = reconstruct_family([order])
    api = next(term for term in terms if term.sku == "API-10K")

    assert api.discount_end_date.value is None
    assert api.discount_end_date.status == "unknown"


def test_null_duration_alone_does_not_prove_full_term():
    order = get_document("OF-2025-0002")

    terms = reconstruct_family([order])
    core = next(term for term in terms if term.sku == "PLT-CORE")

    assert core.discount_end_date.value is None
    assert core.discount_end_date.status == "unknown"