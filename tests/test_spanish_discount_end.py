import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from contract_billing.billing.comparison import compare_billing_setup
from contract_billing.billing.reconstruction_adapter import (
    reconstructed_terms_to_rows,
)
from contract_billing.discount_dates import derive_discount_end_date
from contract_billing.reconstruction import reconstruct_family


def get_family():
    path = Path(__file__).resolve().parents[1] / "data" / "answer_key.json"

    with path.open(encoding="utf-8") as file:
        answer_key = json.load(file)

    return [
        doc for doc in answer_key["documents"]
        if doc["family_id"] == "F023"
    ]


def get_renewal():
    return next(
        doc for doc in get_family()
        if doc["doc_id"] == "RNW-0023-01"
    )


def derive(renewal):
    return derive_discount_end_date(
        renewal,
        index=0,
        start_date=date(2026, 8, 15),
        discount_percent=Decimal("20"),
    )


def test_spanish_date_and_duration_derive_end_with_sources():
    end = derive(get_renewal())

    assert end.status == "derived"
    assert end.value == date(2026, 11, 14)

    fields = {source.field for source in end.sources}
    assert "service_start_date" in fields
    assert "line_items[0].discount_months" in fields


def test_conflicting_spanish_start_date_stays_unknown():
    renewal = get_renewal()
    evidence = next(
        entry for entry in renewal["evidence"]
        if entry["field"] == "service_start_date"
    )
    evidence["text"] = "16 de agosto de 2026"

    end = derive(renewal)

    assert end.status == "unknown"
    assert end.value is None


def test_unrecognized_spanish_month_stays_unknown():
    renewal = get_renewal()
    evidence = next(
        entry for entry in renewal["evidence"]
        if entry["field"] == "service_start_date"
    )
    evidence["text"] = "15 de mesdesconocido de 2026"

    end = derive(renewal)

    assert end.status == "unknown"
    assert end.value is None


def test_duration_that_disagrees_with_value_stays_unknown():
    renewal = get_renewal()
    renewal["fields"]["line_items"][0]["discount_months"] = 4

    end = derive(renewal)

    assert end.status == "unknown"
    assert end.value is None


def test_missing_duration_evidence_stays_unknown():
    renewal = get_renewal()
    renewal["evidence"] = [
        entry for entry in renewal["evidence"]
        if entry["field"] != "line_items[0].discount_months"
    ]

    end = derive(renewal)

    assert end.status == "unknown"
    assert end.value is None


def test_spanish_renewal_can_identify_configured_mismatch():
    terms = reconstruct_family(get_family())
    renewal_term = next(
        term for term in terms
        if term.sku == "SSO-ADD"
        and term.start_date == date(2026, 8, 15)
    )

    expected = reconstructed_terms_to_rows([renewal_term])
    configured = dict(expected[0])
    configured["discount_end_date"] = "2027-02-14"

    findings = compare_billing_setup(
        expected,
        [configured],
        fields=("discount_percent", "discount_end_date"),
    )

    assert len(findings) == 1
    assert findings[0].field == "discount_end_date"
    assert findings[0].status == "mismatch"