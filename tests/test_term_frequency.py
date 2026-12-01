from dataclasses import replace
from datetime import date

from contract_billing.billing.term_frequency import frequency_for_term
from contract_billing.reconstruction import reconstruct_family

from conftest import answer_key_family


def get_term(documents, sku, start):
    return next(
        term for term in reconstruct_family(documents)
        if term.sku == sku and term.start_date == start
    )


def test_original_segment_before_amendment_uses_order_frequency():
    documents = answer_key_family("F001")
    term = get_term(documents, "SEAT-PRO", date(2025, 4, 15))

    frequency = frequency_for_term(term, documents)

    assert frequency.status == "explicit"
    assert frequency.value == "monthly"
    assert frequency.source_document == "OF-2025-0001"


def test_segment_after_amendment_without_frequency_inherits_order_frequency():
    documents = answer_key_family("F001")
    term = get_term(documents, "SEAT-PRO", date(2026, 6, 28))

    frequency = frequency_for_term(term, documents)

    assert frequency.status == "inherited"
    assert frequency.value == "monthly"
    assert frequency.source_document == "OF-2025-0001"


def test_segment_after_amendment_with_conflicting_or_unverified_frequency_stays_unknown():
    # 1. Amendment states a conflicting explicit frequency ("quarterly" vs. "monthly").
    conflicting_docs = answer_key_family("F001")
    amd = next(
        d for d in conflicting_docs if d["fields"]["document_type"] == "amendment"
    )
    amd["fields"]["billing_frequency"] = "quarterly"
    amd["evidence"].append(
        {"field": "billing_frequency", "text": "Quarterly", "page": 1}
    )

    pre_term = get_term(conflicting_docs, "SEAT-PRO", date(2025, 4, 15))
    post_term = get_term(conflicting_docs, "SEAT-PRO", date(2026, 6, 28))

    assert frequency_for_term(pre_term, conflicting_docs).status == "explicit"
    assert frequency_for_term(post_term, conflicting_docs).status == "unknown"

    # 2. Amendment hallucinates "monthly" from a unit-price rate quote ("per unit / month").
    unverified_docs = answer_key_family("F001")
    amd_unverified = next(
        d for d in unverified_docs if d["fields"]["document_type"] == "amendment"
    )
    amd_unverified["fields"]["billing_frequency"] = "monthly"
    amd_unverified["evidence"].append(
        {"field": "billing_frequency", "text": "per unit / month", "page": 1}
    )
    post_unverified = get_term(unverified_docs, "SEAT-PRO", date(2026, 6, 28))
    assert frequency_for_term(post_unverified, unverified_docs).status == "unknown"


def test_segment_spanning_conflicting_amendment_stays_unknown():
    documents = answer_key_family("F001")
    amd = next(
        d for d in documents if d["fields"]["document_type"] == "amendment"
    )
    amd["fields"]["billing_frequency"] = "quarterly"
    amd["evidence"].append(
        {"field": "billing_frequency", "text": "Quarterly", "page": 1}
    )
    term = get_term(documents, "SEAT-PRO", date(2025, 4, 15))

    # Invent a segment spanning the conflicting amendment to test the safeguard.
    term = replace(term, end_date=date(2027, 4, 14))

    frequency = frequency_for_term(term, documents)

    assert frequency.status == "unknown"
    assert frequency.value is None


def test_renewal_uses_its_own_frequency():
    documents = answer_key_family("F023")
    term = get_term(documents, "SSO-ADD", date(2026, 8, 15))

    frequency = frequency_for_term(term, documents)

    assert frequency.status == "explicit"
    assert frequency.value == "quarterly"
    assert frequency.source_document == "RNW-0023-01"


def test_missing_order_frequency_evidence_stays_unknown():
    documents = answer_key_family("F001")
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