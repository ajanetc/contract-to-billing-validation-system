import pytest

from contract_billing.billing.term_context import extract_billing_context


def document():
    return {
        "doc_id": "OF-1",
        "fields": {
            "document_type": "order_form",
            "billing_frequency": "monthly",
            "currency": "USD",
        },
        "evidence": [
            {
                "field": "billing_frequency",
                "text": "Monthly",
                "page": 1,
            },
            {
                "field": "currency",
                "text": "USD",
                "page": 1,
            },
        ],
    }


def test_explicit_context_retains_sources():
    context = extract_billing_context(document())

    assert context.billing_frequency.value == "monthly"
    assert context.billing_frequency.status == "explicit"
    assert context.billing_frequency.source_document == "OF-1"
    assert context.billing_frequency.quote == "Monthly"
    assert context.billing_frequency.page == 1

    assert context.currency.value == "USD"
    assert context.currency.status == "explicit"
    assert context.currency.source_document == "OF-1"


@pytest.mark.parametrize(
    ("value", "quote"),
    [
        ("monthly", "mensual"),
        ("quarterly", "Trimestral"),
        ("annual", "Anual"),
        ("annual", "Annually"),
        ("quarterly", "Fees are billed quarterly in USD."),
        ("annual", "Billing Frequency Annually"),
        (
            "quarterly",
            "Los importes se facturan con periodicidad trimestral en EUR",
        ),
    ],
)
def test_supported_frequency_quotes(value, quote):
    doc = document()
    doc["fields"]["billing_frequency"] = value
    doc["evidence"][0]["text"] = quote

    context = extract_billing_context(doc)

    assert context.billing_frequency.value == value
    assert context.billing_frequency.status == "explicit"


def test_conflicting_frequency_quote_stays_unknown():
    doc = document()
    doc["evidence"][0]["text"] = "Monthly or quarterly"

    context = extract_billing_context(doc)

    assert context.billing_frequency.value is None
    assert context.billing_frequency.status == "unknown"


@pytest.mark.parametrize(
    ("value", "quote"),
    [
        ("USD", "Fees are billed quarterly in USD."),
        ("USD", "Currency USD"),
        ("EUR", "Los importes se facturan con periodicidad trimestral en EUR"),
    ],
)
def test_supported_narrative_currency_quotes(value, quote):
    doc = document()
    doc["fields"]["currency"] = value
    doc["evidence"][1]["text"] = quote

    context = extract_billing_context(doc)

    assert context.currency.value == value
    assert context.currency.status == "explicit"


def test_missing_frequency_evidence_stays_unknown():
    doc = document()
    doc["evidence"] = [
        entry for entry in doc["evidence"]
        if entry["field"] != "billing_frequency"
    ]

    context = extract_billing_context(doc)

    assert context.billing_frequency.value is None
    assert context.billing_frequency.status == "unknown"


def test_frequency_value_and_quote_must_agree():
    doc = document()
    doc["evidence"][0]["text"] = "Quarterly"

    context = extract_billing_context(doc)

    assert context.billing_frequency.value is None
    assert context.billing_frequency.status == "unknown"


def test_currency_symbol_alone_is_not_assumed_to_mean_usd():
    doc = document()
    doc["evidence"][1]["text"] = "$"

    context = extract_billing_context(doc)

    assert context.currency.value is None
    assert context.currency.status == "unknown"


def test_duplicate_currency_evidence_stays_unknown():
    doc = document()
    doc["evidence"].append(
        {"field": "currency", "text": "USD", "page": 2}
    )

    context = extract_billing_context(doc)

    assert context.currency.value is None
    assert context.currency.status == "unknown"


def test_invalid_evidence_page_stays_unknown():
    doc = document()
    doc["evidence"][0]["page"] = 0

    context = extract_billing_context(doc)

    assert context.billing_frequency.value is None
    assert context.billing_frequency.status == "unknown"