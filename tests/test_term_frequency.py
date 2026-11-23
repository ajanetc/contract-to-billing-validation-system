import json
from dataclasses import replace
from datetime import date
from pathlib import Path

from contract_billing.billing.term_frequency import frequency_for_term
from contract_billing.reconstruction import reconstruct_family


def get_family(family_id):
    path = Path(__file__).resolve().parents[1] / "data" / "answer_key.json"

    with path.open(encoding="utf-8") as file:
        answer_key = json.load(file)

    return [
        doc for doc in answer_key["documents"]
        if doc["family_id"] == family_id
    ]


def get_term(documents, sku, start):
    return next(
        term for term in reconstruct_family(documents)
        if term.sku == sku and term.start_date == start
    )


def test_original_segment_before_amendment_uses_order_frequency():
    documents = get_family("F001")
    term = get_term(documents, "SEAT-PRO", date(2025, 4, 15))

    frequency = frequency_for_term(term, documents)

    assert frequency.status == "explicit"
    assert frequency.value == "monthly"
    assert frequency.source_document == "OF-2025-0001"


def test_segment_after_amendment_stays_unknown():
    documents = get_family("F001")
    term = get_term(documents, "SEAT-PRO", date(2026, 6, 28))

    frequency = frequency_for_term(term, documents)

    assert frequency.status == "unknown"
    assert frequency.value is None


def test_segment_spanning_amendment_stays_unknown():
    documents = get_family("F001")
    term = get_term(documents, "SEAT-PRO", date(2025, 4, 15))

    # Invent a segment spanning the amendment to test the safeguard.
    term = replace(term, end_date=date(2027, 4, 14))

    frequency = frequency_for_term(term, documents)

    assert frequency.status == "unknown"
    assert frequency.value is None


def test_renewal_uses_its_own_frequency():
    documents = get_family("F023")
    term = get_term(documents, "SSO-ADD", date(2026, 8, 15))

    frequency = frequency_for_term(term, documents)

    assert frequency.status == "explicit"
    assert frequency.value == "quarterly"
    assert frequency.source_document == "RNW-0023-01"


def test_missing_order_frequency_evidence_stays_unknown():
    documents = get_family("F001")
    term = get_term(documents, "SEAT-PRO", date(2025, 4, 15))

    order = next(
        doc for doc in documents
        if doc["fields"]["document_type"] == "order_form"
    )
    order["evidence"] = [
        entry for entry in order["evidence"]
        if entry["field"] != "billing_frequency"
    ]

    frequency = frequency_for_term(term, documents)

    assert frequency.status == "unknown"
    assert frequency.value is None