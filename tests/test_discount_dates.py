"""Tests for discount end-date derivation across English, Spanish, full-term, and relative dates."""

from datetime import date
from decimal import Decimal

import pytest

from contract_billing.billing.comparison import compare_billing_setup
from contract_billing.billing.reconstruction_adapter import (
    reconstructed_terms_to_rows,
)
from contract_billing.discount_dates import derive_discount_end_date
from contract_billing.number_words import parse_number_word
from contract_billing.reconstruction import reconstruct_family

from conftest import answer_key_document, answer_key_family


def _order_with_full_term_quote():
    order = answer_key_document("OF-2025-0002")
    discount_evidence = next(
        entry for entry in order["evidence"]
        if entry["field"] == "line_items[0].discount_percent"
    )
    discount_evidence["text"] = "5% for the full term"
    return order


def _derive_spanish_renewal(renewal):
    return derive_discount_end_date(
        renewal,
        index=0,
        start_date=date(2026, 8, 15),
        discount_percent=Decimal("20"),
    )


# ---------- Duration-based discount end dates ----------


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
    order = answer_key_document("OF-2025-0004")

    terms = reconstruct_family([order])
    term = next(term for term in terms if term.sku == sku)

    assert term.discount_end_date.value == expected_end
    assert term.discount_end_date.status == "derived"

    source_fields = {source.field for source in term.discount_end_date.sources}
    assert "service_start_date" in source_fields
    assert duration_field in source_fields
    assert all(
        source.document_id == "OF-2025-0004"
        for source in term.discount_end_date.sources
    )


def test_discount_duration_without_evidence_remains_unknown():
    order = answer_key_document("OF-2025-0004")
    order["evidence"] = [
        entry for entry in order["evidence"]
        if entry["field"] != "line_items[0].discount_months"
    ]

    terms = reconstruct_family([order])
    api = next(term for term in terms if term.sku == "API-10K")

    assert api.discount_end_date.value is None
    assert api.discount_end_date.status == "unknown"


def test_null_duration_alone_does_not_prove_full_term():
    order = answer_key_document("OF-2025-0002")

    terms = reconstruct_family([order])
    core = next(term for term in terms if term.sku == "PLT-CORE")

    assert core.discount_end_date.value is None
    assert core.discount_end_date.status == "unknown"


# ---------- Full-term discounts ----------


def test_full_term_discount_uses_evidenced_term_end():
    terms = reconstruct_family([_order_with_full_term_quote()])
    end = next(term for term in terms if term.sku == "PLT-CORE").discount_end_date

    assert end.value == date(2026, 7, 31)
    assert end.status == "derived"

    source_fields = {source.field for source in end.sources}
    assert "line_items[0].discount_percent" in source_fields
    assert "term_end_date" in source_fields


@pytest.mark.parametrize("end_quote", [None, "July 30, 2026"])
def test_missing_or_mismatched_term_end_remains_unknown(end_quote):
    order = _order_with_full_term_quote()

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

    terms = reconstruct_family([order])
    end = next(term for term in terms if term.sku == "PLT-CORE").discount_end_date

    assert end.value is None
    assert end.status == "unknown"


def test_conflicting_duration_evidence_remains_unknown():
    order = _order_with_full_term_quote()
    order["evidence"].append({
        "field": "line_items[0].discount_months",
        "text": "for the first 3 months",
        "page": 2,
    })

    terms = reconstruct_family([order])
    end = next(term for term in terms if term.sku == "PLT-CORE").discount_end_date

    assert end.value is None
    assert end.status == "unknown"


# ---------- Relative service starts ----------


def test_relative_start_derives_discount_end_with_sources():
    terms = reconstruct_family([answer_key_document("OF-2026-0047")])
    end = next(term for term in terms if term.sku == "API-10K").discount_end_date

    assert end.value == date(2026, 7, 13)
    assert end.status == "derived"

    source_fields = {source.field for source in end.sources}
    assert "effective_date" in source_fields
    assert "service_start_date" in source_fields
    assert "line_items[0].discount_months" in source_fields


def test_missing_effective_date_evidence_stays_unknown():
    order = answer_key_document("OF-2026-0047")
    order["evidence"] = [
        entry for entry in order["evidence"]
        if entry["field"] != "effective_date"
    ]

    terms = reconstruct_family([order])
    end = next(term for term in terms if term.sku == "API-10K").discount_end_date

    assert end.value is None
    assert end.status == "unknown"


def test_conflicting_effective_date_quote_stays_unknown():
    order = answer_key_document("OF-2026-0047")
    evidence = next(
        entry for entry in order["evidence"]
        if entry["field"] == "effective_date"
    )
    evidence["text"] = "16 March 2026"

    terms = reconstruct_family([order])
    end = next(term for term in terms if term.sku == "API-10K").discount_end_date

    assert end.value is None
    assert end.status == "unknown"


def test_inconsistent_resolved_start_stays_unknown():
    order = answer_key_document("OF-2026-0047")
    order["fields"]["service_start_date"] = "2026-04-15"

    terms = reconstruct_family([order])
    end = next(term for term in terms if term.sku == "API-10K").discount_end_date

    assert end.value is None
    assert end.status == "unknown"


def test_unsupported_relative_wording_stays_unknown():
    order = answer_key_document("OF-2026-0047")
    evidence = next(
        entry for entry in order["evidence"]
        if entry["field"] == "service_start_date"
    )
    evidence["text"] = "one business month after the Effective Date"

    terms = reconstruct_family([order])
    end = next(term for term in terms if term.sku == "API-10K").discount_end_date

    assert end.value is None
    assert end.status == "unknown"


def test_compound_english_thirty_one_days_relative_start_derives_discount_end():
    order = answer_key_document("OF-2026-0047")
    order["fields"]["service_start_date"] = "2026-04-15"  # 2026-03-15 + 31 days
    evidence = next(
        entry for entry in order["evidence"]
        if entry["field"] == "service_start_date"
    )
    evidence["text"] = "thirty-one days after the Effective Date"

    terms = reconstruct_family([order])
    end = next(term for term in terms if term.sku == "API-10K").discount_end_date

    assert end.status == "derived"
    assert end.value == date(2026, 7, 14)


def test_spanish_siete_por_ciento_and_extended_number_words():
    order = answer_key_document("OF-2026-0039")
    order["fields"]["line_items"][1]["discount_percent"] = "7"
    for entry in order["evidence"]:
        if entry["field"] == "line_items[1].discount_percent":
            entry["text"] = "con un descuento del siete por ciento durante todo el plazo"

    terms = {t.sku: t for t in reconstruct_family([order])}
    assert terms["SEAT-STD"].discount_end_date.status == "derived"
    assert terms["SEAT-STD"].discount_end_date.value == date(2027, 1, 30)

    assert parse_number_word("thirty-one") == 31
    assert parse_number_word("thirty one") == 31
    assert parse_number_word("ninety-nine") == 99
    assert parse_number_word("siete") == 7
    assert parse_number_word("dieciséis") == 16
    assert parse_number_word("dieciseis") == 16
    assert parse_number_word("veintidós") == 22
    assert parse_number_word("veintidos") == 22
    assert parse_number_word("noventa y nueve") == 99
    assert parse_number_word("un") == 1
    assert parse_number_word("uno") == 1


def test_derived_relative_date_can_identify_configured_mismatch():
    terms = reconstruct_family([answer_key_document("OF-2026-0047")])
    term = next(term for term in terms if term.sku == "API-10K")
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


# ---------- Spanish dates and bilingual conflicts ----------


def test_spanish_date_and_duration_derive_end_with_sources():
    end = _derive_spanish_renewal(answer_key_document("RNW-0023-01"))

    assert end.status == "derived"
    assert end.value == date(2026, 11, 14)

    fields = {source.field for source in end.sources}
    assert "service_start_date" in fields
    assert "line_items[0].discount_months" in fields


@pytest.mark.parametrize(
    "start_quote",
    ["16 de agosto de 2026", "15 de mesdesconocido de 2026"],
)
def test_invalid_or_conflicting_spanish_start_date_stays_unknown(start_quote):
    renewal = answer_key_document("RNW-0023-01")
    evidence = next(
        entry for entry in renewal["evidence"]
        if entry["field"] == "service_start_date"
    )
    evidence["text"] = start_quote

    end = _derive_spanish_renewal(renewal)

    assert end.status == "unknown"
    assert end.value is None


def test_spanish_duration_disagreement_or_missing_evidence_stays_unknown():
    disagreement = answer_key_document("RNW-0023-01")
    disagreement["fields"]["line_items"][0]["discount_months"] = 4
    disagreement_end = _derive_spanish_renewal(disagreement)
    assert disagreement_end.status == "unknown"
    assert disagreement_end.value is None

    missing = answer_key_document("RNW-0023-01")
    missing["evidence"] = [
        entry for entry in missing["evidence"]
        if entry["field"] != "line_items[0].discount_months"
    ]
    missing_end = _derive_spanish_renewal(missing)
    assert missing_end.status == "unknown"
    assert missing_end.value is None


def test_spanish_renewal_can_identify_configured_mismatch():
    terms = reconstruct_family(answer_key_family("F023"))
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


@pytest.mark.parametrize(
    "full_term_quote",
    [
        "20 % durante todo el plazo",
        "20 % por todo el período",
        "20% for the full term",
    ],
)
def test_conflicting_full_term_and_english_duration_stays_unknown(
    full_term_quote,
):
    renewal = answer_key_document("RNW-0023-01")

    for entry in renewal["evidence"]:
        if entry["field"] == "line_items[0].discount_percent":
            entry["text"] = full_term_quote
        elif entry["field"] == "line_items[0].discount_months":
            entry["text"] = "for the first 3 months"

    end = _derive_spanish_renewal(renewal)

    assert end.status == "unknown"
    assert end.value is None


def test_spanish_percentage_disagreement_stays_unknown():
    renewal = answer_key_document("RNW-0023-01")
    for entry in renewal["evidence"]:
        if entry["field"] == "line_items[0].discount_percent":
            entry["text"] = "21 %"

    end = _derive_spanish_renewal(renewal)

    assert end.status == "unknown"
    assert end.value is None


# ---------- Extracted sentence, header-label, numeric-date, and word-discount formats ----------


def test_word_discounts_and_sentence_quotes_derive_duration_and_full_term():
    order = answer_key_document("OF-2026-0047")
    for entry in order["evidence"]:
        if entry["field"] == "effective_date":
            entry["text"] = "effective as of 15 March 2026"
        elif entry["field"] == "service_start_date":
            entry["text"] = "The subscription term begins thirty days after the Effective Date"
        elif entry["field"] == "term_end_date":
            entry["text"] = "ends on 13 April 2027"
        elif entry["field"] == "line_items[0].discount_percent":
            entry["text"] = "less a discount of twenty percent for the first 3 months"
        elif entry["field"] == "line_items[0].discount_months":
            entry["text"] = "less a discount of twenty percent for the first 3 months"
        elif entry["field"] == "line_items[1].discount_percent":
            entry["text"] = "less a discount of twenty percent for the full term"

    terms = {t.sku: t for t in reconstruct_family([order])}

    assert terms["API-10K"].discount_end_date.status == "derived"
    assert terms["API-10K"].discount_end_date.value == date(2026, 7, 13)
    assert terms["PLT-ENT"].discount_end_date.status == "derived"
    assert terms["PLT-ENT"].discount_end_date.value == date(2027, 4, 13)


def test_spanish_word_and_numeric_full_term_discounts_derive_end():
    order = answer_key_document("OF-2026-0039")
    for entry in order["evidence"]:
        if entry["field"] == "effective_date":
            entry["text"] = "entra en vigor el 2026-01-01"
        elif entry["field"] == "service_start_date":
            entry["text"] = "El plazo de suscripción comienza treinta días después de la Fecha de Entrada en Vigor"
        elif entry["field"] == "term_end_date":
            entry["text"] = "finaliza el 2027-01-30"
        elif entry["field"] == "line_items[1].discount_percent":
            entry["text"] = "con un descuento del diez por ciento durante todo el plazo"
        elif entry["field"] == "line_items[2].discount_percent":
            entry["text"] = "con un descuento del veinte por ciento durante los primeros 3 meses"
        elif entry["field"] == "line_items[2].discount_months":
            entry["text"] = "con un descuento del veinte por ciento durante los primeros 3 meses"

    terms = {t.sku: t for t in reconstruct_family([order])}

    assert terms["SEAT-STD"].discount_end_date.status == "derived"
    assert terms["SEAT-STD"].discount_end_date.value == date(2027, 1, 30)
    assert terms["PLT-CORE"].discount_end_date.status == "derived"
    assert terms["PLT-CORE"].discount_end_date.value == date(2026, 4, 29)


def test_table_label_prefixed_dates_and_language_scoped_slash_dates():
    order = _order_with_full_term_quote()
    for entry in order["evidence"]:
        if entry["field"] == "service_start_date":
            entry["text"] = "Service Start Date\n08/01/2025"
        elif entry["field"] == "term_end_date":
            entry["text"] = "Term End Date\n07/31/2026"

    end = reconstruct_family([order])[0].discount_end_date
    assert end.status == "derived"
    assert end.value == date(2026, 7, 31)

    # Without explicit language, slash dates are ambiguous and must remain unknown.
    order_no_lang = _order_with_full_term_quote()
    del order_no_lang["fields"]["language"]
    for entry in order_no_lang["evidence"]:
        if entry["field"] == "term_end_date":
            entry["text"] = "07/31/2026"

    ambiguous_end = reconstruct_family([order_no_lang])[0].discount_end_date
    assert ambiguous_end.status == "unknown"
    assert ambiguous_end.value is None


@pytest.mark.parametrize(
    "conditional_quote",
    [
        "less a discount of 20% for the first 3 months if paid annually",
        "con un descuento del 20 % durante los primeros 3 meses sujeto a volumen",
    ],
)
def test_conditional_discount_wording_remains_unknown(conditional_quote):
    order = answer_key_document("OF-2025-0004")
    for entry in order["evidence"]:
        if entry["field"] == "line_items[0].discount_months":
            entry["text"] = conditional_quote

    api = next(t for t in reconstruct_family([order]) if t.sku == "API-10K")
    assert api.discount_end_date.status == "unknown"
    assert api.discount_end_date.value is None
