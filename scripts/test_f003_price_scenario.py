"""Test an in-memory price error against the F003 saved extractions."""

import re
from pathlib import Path

from contract_billing.billing.comparison import compare_billing_setup
from contract_billing.billing.reconstruction_adapter import (
    reconstructed_terms_to_rows,
)
from contract_billing.check_evidence import check_document_evidence
from contract_billing.pdf_reader import read_pdf_pages
from contract_billing.reconstruction import reconstruct_family

from report_f003_pilot import (
    DOCUMENT_IDS,
    FAMILY_ID,
    load_saved_extraction,
    read_csv,
    reconstruction_record,
)


def main():
    records = []

    for document_id in DOCUMENT_IDS:
        _, extracted = load_saved_extraction(document_id)
        pages = read_pdf_pages(
            Path("data/documents") / f"{document_id}.pdf"
        )
        checks = check_document_evidence(extracted, pages)

        if not checks or any(not check["quote_found"] for check in checks):
            raise ValueError(f"{document_id}: evidence needs review")

        if (
            extracted.currency.value != "USD"
            or not re.search(
                r"(?<![A-Za-z])USD(?![A-Za-z])",
                extracted.currency.quote,
                re.IGNORECASE,
            )
        ):
            raise ValueError(f"{document_id}: currency needs review")

        records.append(reconstruction_record(document_id, extracted))

    terms = reconstruct_family(records)
    expected = reconstructed_terms_to_rows(terms)

    configured = [
        row for row in read_csv(Path("data/billing_setup.csv"))
        if row["family_id"] == FAMILY_ID
    ]

    if not configured or any(row["currency"] != "USD" for row in configured):
        raise ValueError("Configured currency needs review")

    fields = ("quantity", "unit_price")
    baseline = compare_billing_setup(expected, configured, fields=fields)

    if baseline:
        raise ValueError(
            "The original quantity/price comparison has findings; "
            "review them before running the scenario"
        )

    original_term = next(
        term for term in terms
        if term.sku == "API-10K"
        and term.unit_price.source_document == "OF-2025-0003"
    )

    # Copy the rows so the CSV and original in-memory data remain untouched.
    simulated = [dict(row) for row in configured]
    targets = [row for row in simulated if row["setup_id"] == "S0008"]

    if len(targets) != 1:
        raise ValueError("Expected exactly one S0008 setup row")

    target = targets[0]
    old_price = str(original_term.unit_price.value)

    if target["unit_price"] == old_price:
        raise ValueError("The simulated price would not change the setup")

    target["unit_price"] = old_price

    findings = compare_billing_setup(expected, simulated, fields=fields)

    print("Original quantity/price findings:", len(baseline))
    print("Scenario: S0008 keeps the old API price in memory")
    print("Simulated findings:", len(findings))

    for finding in findings:
        print(
            f"  {finding.sku} / {finding.start_date} to "
            f"{finding.end_date} / {finding.field} / {finding.status} / "
            f"expected={finding.expected}, actual={finding.actual}"
        )

        if finding.field == "unit_price":
            source_term = next(
                term for term in terms
                if term.sku == finding.sku
                and term.start_date <= finding.start_date
                and term.end_date >= finding.end_date
            )
            print(
                f"    Price source: {source_term.unit_price.source_document}, "
                f"page {source_term.unit_price.page}"
            )
            print(f"    Quote: {source_term.unit_price.quote}")

    print("\nNo billing setup file was changed.")


if __name__ == "__main__":
    main()