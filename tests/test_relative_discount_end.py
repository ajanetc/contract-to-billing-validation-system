import json
from datetime import date
from pathlib import Path

from contract_billing.billing.comparison import compare_billing_setup
from contract_billing.billing.reconstruction_adapter import (
    reconstructed_terms_to_rows,
)
from contract_billing.reconstruction import reconstruct_family


def get_order():
    path = Path(__file__).resolve().parents[1] / "data" / "answer_key.json"

    with path.open(encoding="utf-8") as file:
        answer_key = json.load(file)

    return next(
        doc for doc in answer_key["documents"]
        if doc["doc_id"] == "OF-2026-0047"
    )


def api_term(order):
    terms = reconstruct_family([order])
    return next(term for term in terms if term.sku == "API-10K")


def test_relative_start_derives_discount_end_with_sources():
    term = api_term(get_order())
    end = term.discount_end_date

    assert end.value == date(2026, 7, 13)
    assert end.status == "derived"

    source_fields = {source.field for source in end.sources}
    assert "effective_date" in source_fields
    assert "service_start_date" in source_fields
    assert "line_items[0].discount_months" in source_fields


def test_missing_effective_date_evidence_stays_unknown():
    order = get_order()
    order["evidence"] = [
        entry for entry in order["evidence"]
        if entry["field"] != "effective_date"
    ]

    end = api_term(order).discount_end_date

    assert end.value is None
    assert end.status == "unknown"


def test_conflicting_effective_date_quote_stays_unknown():
    order = get_order()

    evidence = next(
        entry for entry in order["evidence"]
        if entry["field"] == "effective_date"
    )
    evidence["text"] = "16 March 2026"

    end = api_term(order).discount_end_date

    assert end.value is None
    assert end.status == "unknown"


def test_inconsistent_resolved_start_stays_unknown():
    order = get_order()
    order["fields"]["service_start_date"] = "2026-04-15"

    end = api_term(order).discount_end_date

    assert end.value is None
    assert end.status == "unknown"


def test_unsupported_relative_wording_stays_unknown():
    order = get_order()

    evidence = next(
        entry for entry in order["evidence"]
        if entry["field"] == "service_start_date"
    )
    evidence["text"] = "thirty-one days after the Effective Date"

    end = api_term(order).discount_end_date

    assert end.value is None
    assert end.status == "unknown"


def test_derived_date_can_identify_configured_mismatch():
    term = api_term(get_order())
    expected = reconstructed_terms_to_rows([term])

    configured = dict(expected[0])
    configured["discount_end_date"] = "2026-10-13"

    findings = compare_billing_setup(
        expected,
        [configured],
        fields=("discount_percent", "discount_end_date"),
    )

    assert len(findings) == 1
    assert findings[0].field == "discount_end_date"
    assert findings[0].status == "mismatch"