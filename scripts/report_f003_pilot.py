"""Exploratory family report using saved extractions, PDFs, and setup rows.

The caller must supply the complete document family. This report does not
create invoices or establish that quotes semantically prove their values.
"""

import argparse
import csv
import json
import re
from pathlib import Path

from contract_billing.billing.comparison import compare_billing_setup
from contract_billing.billing.reconstruction_adapter import (
    reconstructed_terms_to_rows,
)
from contract_billing.check_evidence import check_document_evidence
from contract_billing.extraction_records import extraction_to_record
from contract_billing.pdf_reader import read_pdf_pages
from contract_billing.reconstruction import reconstruct_family
from contract_billing.validate_extraction import parse_saved_extraction


# Defaults retain the original F003 pilot and sensitivity-check behavior.
FAMILY_ID = "F003"
DOCUMENT_IDS = ("OF-2025-0003", "AMD-0003-01")
MODEL = "claude-sonnet-4-6"
REVISION = "relative-and-discount-v2"
VERSION = "A"


def _validate_selection(family_id, document_ids):
    if not isinstance(family_id, str) or not re.fullmatch(
        r"[A-Za-z0-9_-]+", family_id
    ):
        raise ValueError("Invalid family ID")

    if not document_ids:
        raise ValueError("At least one document ID is required")

    if len(document_ids) != len(set(document_ids)):
        raise ValueError("Duplicate document IDs")

    for document_id in document_ids:
        if not isinstance(document_id, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]+", document_id
        ):
            raise ValueError(f"Invalid document ID: {document_id!r}")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Review a family using saved extraction responses."
    )
    parser.add_argument(
        "family_id",
        nargs="?",
        help="Family ID; omit all positional arguments for the F003 pilot",
    )
    parser.add_argument(
        "document_ids",
        nargs="*",
        help="All document IDs belonging to the selected family",
    )
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--revision", default=REVISION)
    parser.add_argument("--version", choices=("A", "B"), default=VERSION)

    args = parser.parse_args(argv)

    if args.family_id is None:
        args.family_id = FAMILY_ID
        args.document_ids = list(DOCUMENT_IDS)
    elif not args.document_ids:
        parser.error("Provide the complete document list for the family")

    try:
        _validate_selection(args.family_id, args.document_ids)
    except ValueError as error:
        parser.error(str(error))

    return args


def read_csv(path):
    with path.open(newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def load_saved_extraction(
    document_id,
    model=MODEL,
    revision=REVISION,
    version=VERSION,
):
    matches = []

    for path in Path("results/extractions").glob("*.json"):
        result = json.loads(path.read_text(encoding="utf-8"))

        if (
            result.get("document_id") == document_id
            and result.get("model") == model
            and result.get("prompt_revision") == revision
            and result.get("prompt_version") == version
        ):
            matches.append((path, result))

    if len(matches) != 1:
        raise ValueError(
            f"{document_id}: expected one saved response, found {len(matches)}"
        )

    path, result = matches[0]
    extracted = parse_saved_extraction(result)

    if extracted.document_number.value != document_id:
        raise ValueError(f"{document_id}: extracted document number differs")

    if extracted.relative_service_start_days is not None:
        raise ValueError(
            f"{document_id}: relative starts are outside this pilot's scope"
        )

    return path, extracted


def reconstruction_record(document_id, extracted, family_id=FAMILY_ID):
    return extraction_to_record(
        extracted,
        document_id=document_id,
        family_id=family_id,
    )


def report_family(family_id, document_ids, model, revision, version):
    _validate_selection(family_id, document_ids)

    records = []
    extractions = []

    print(f"=== {family_id}: saved extraction review ===")
    print("Document list supplied:", ", ".join(document_ids))
    print("The caller must verify that this document list is complete.")

    for document_id in document_ids:
        path, extracted = load_saved_extraction(
            document_id,
            model=model,
            revision=revision,
            version=version,
        )
        pages = read_pdf_pages(
            Path("data/documents") / f"{document_id}.pdf"
        )
        checks = check_document_evidence(extracted, pages)
        missing = [check for check in checks if not check["quote_found"]]

        print(f"\n{document_id}")
        print(f"  Saved response: {path}")
        print(f"  Quotes found: {len(checks) - len(missing)}/{len(checks)}")

        if not checks or missing:
            for check in missing:
                print(
                    f"  Quote not found: {check['field']} / "
                    f"page {check['page']} / {check['quote']!r}"
                )
            raise ValueError("Review evidence before comparing")

        records.append(reconstruction_record(document_id, extracted, family_id))
        extractions.append(extracted)

    terms = reconstruct_family(records)
    expected_rows = reconstructed_terms_to_rows(terms)

    setup_rows = [
        row for row in read_csv(Path("data/billing_setup.csv"))
        if row["family_id"] == family_id
    ]

    if not setup_rows:
        raise ValueError(f"No billing setup rows found for {family_id}")

    orders = [
        doc for doc in extractions
        if doc.document_type.value == "order_form"
    ]
    if len(orders) != 1:
        raise ValueError("Exactly one extracted order form is required")

    customer = orders[0].customer_name.value
    if any(row["customer_name"] != customer for row in setup_rows):
        raise ValueError("Billing setup customer does not match the order form")

    print("\n=== Reconstructed recurring terms ===")
    for term in terms:
        print(f"\n{term.sku}: {term.start_date} to {term.end_date}")
        print(
            f"  Quantity: {term.quantity.value} / "
            f"{term.quantity.source_document}, page {term.quantity.page}"
        )
        print(f"    Quote: {term.quantity.quote}")
        print(
            f"  Unit price: {term.unit_price.value} / "
            f"{term.unit_price.source_document}, page {term.unit_price.page}"
        )
        print(f"    Quote: {term.unit_price.quote}")
        print(
            f"  Discount: {term.discount_percent.value} "
            f"({term.discount_percent.status})"
        )

    currencies = {doc.currency.value for doc in extractions}
    fields = ["quantity", "discount_percent", "discount_end_date"]

    if len(currencies) == 1:
        currency = next(iter(currencies))
        pattern = rf"(?<![A-Za-z]){re.escape(currency)}(?![A-Za-z])"

        quotes_contain_currency = all(
            re.search(pattern, doc.currency.quote, re.IGNORECASE)
            for doc in extractions
        )
        setup_currencies_match = all(
            row["currency"] == currency for row in setup_rows
        )

        if quotes_contain_currency and setup_currencies_match:
            fields.insert(1, "unit_price")

    findings = compare_billing_setup(
        expected_rows,
        setup_rows,
        fields=tuple(fields),
    )

    print("\n=== Recurring setup comparison ===")
    print(f"Checked fields: {', '.join(fields)}")
    print("Coverage is also checked.")

    if "unit_price" not in fields:
        print("Unit price: needs review because currency wasn't established")

    print(f"Findings: {len(findings)}")
    for finding in findings:
        print(
            f"  {finding.sku} / {finding.start_date} to "
            f"{finding.end_date} / {finding.field} / {finding.status} / "
            f"expected={finding.expected}, actual={finding.actual}"
        )

    print("\n=== One-time items ===")
    for document_id, extracted in zip(document_ids, extractions):
        for charge in extracted.one_time_charges:
            print(
                f"  Extracted from {document_id}: "
                f"{charge.kind.value} / {charge.description.value} / "
                f"{charge.amount.value}"
            )
            print(
                f"    Amount quote, page {charge.amount.page}: "
                f"{charge.amount.quote}"
            )

    configured_items = [
        row for row in read_csv(Path("data/billing_one_time_items.csv"))
        if row["family_id"] == family_id
    ]

    for item in configured_items:
        print(
            f"  Configured: {item['item_id']} / {item['kind']} / "
            f"{item['description']} / {item['amount']} / "
            f"date={item['charge_date']} / {item['currency']}"
        )

    print(
        "\nOne-time item matching and charge dates need review; "
        "this report does not automatically compare them."
    )
    print(
        "Frequency is not automatically compared. Quote presence does not "
        "prove semantic correctness."
    )


def main(argv=None):
    args = parse_args(argv)
    report_family(
        args.family_id,
        args.document_ids,
        args.model,
        args.revision,
        args.version,
    )


if __name__ == "__main__":
    main()