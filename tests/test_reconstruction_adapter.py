from datetime import date
from decimal import Decimal

from contract_billing.billing.comparison import compare_billing_setup
from contract_billing.billing.reconstruction_adapter import (
    reconstructed_terms_to_rows,
)
from contract_billing.discount_dates import EvidenceSource, SourcedDate
from contract_billing.reconstruction import ReconstructedTerm, SourcedValue


def sourced(value):
    return SourcedValue(
        value=value,
        status="explicit",
        source_document="OF-1",
        quote="example",
        page=1,
    )


def example_term():
    return ReconstructedTerm(
        family_id="F1",
        sku="SEAT-STD",
        start_date=date(2026, 1, 1),
        end_date=date(2026, 12, 31),
        quantity=sourced(5),
        unit_price=sourced(Decimal("100.00")),
        discount_percent=sourced(Decimal("10")),
        discount_end_date=SourcedDate(
            value=date(2026, 3, 31),
            status="derived",
            sources=(
                EvidenceSource(
                    document_id="OF-1",
                    field="line_items[0].discount_months",
                    quote="for the first 3 months",
                    page=1,
                ),
            ),
        ),
    )


def test_adapter_carries_reconstructed_values():
    rows = reconstructed_terms_to_rows([example_term()])

    assert len(rows) == 1
    row = rows[0]

    assert row["family_id"] == "F1"
    assert row["sku"] == "SEAT-STD"
    assert row["start_date"] == "2026-01-01"
    assert row["end_date"] == "2026-12-31"
    assert row["quantity"] == 5
    assert row["unit_price"] == Decimal("100.00")
    assert row["discount_percent"] == Decimal("10")
    assert row["discount_end_date"] == "2026-03-31"

    # These are not present on ReconstructedTerm.
    assert "billing_frequency" not in row
    assert "currency" not in row


def test_unknown_discount_is_not_converted_to_zero():
    term = example_term()

    from dataclasses import replace

    term = replace(
        term,
        discount_percent=SourcedValue(value=None, status="unknown"),
        discount_end_date=SourcedDate(value=None, status="unknown"),
    )

    row = reconstructed_terms_to_rows([term])[0]

    assert row["discount_percent"] is None
    assert row["discount_end_date"] is None


def test_unknown_discount_requires_review_in_comparison():
    term = example_term()

    from dataclasses import replace

    term = replace(
        term,
        discount_percent=SourcedValue(value=None, status="unknown"),
        discount_end_date=SourcedDate(value=None, status="unknown"),
    )

    expected_rows = reconstructed_terms_to_rows([term])
    configured = dict(expected_rows[0])
    configured["discount_percent"] = "0"

    findings = compare_billing_setup(
        expected_rows,
        [configured],
        fields=("discount_percent",),
    )

    assert len(findings) == 1
    assert findings[0].field == "discount_percent"
    assert findings[0].status == "needs_review"


def test_adapter_does_not_change_original_term():
    term = example_term()

    reconstructed_terms_to_rows([term])

    assert term.discount_percent.source_document == "OF-1"
    assert term.discount_end_date.sources[0].document_id == "OF-1"