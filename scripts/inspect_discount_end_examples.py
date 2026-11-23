import csv
import json
from pathlib import Path

from contract_billing.billing.comparison import compare_billing_setup
from contract_billing.billing.reconstruction_adapter import (
    reconstructed_terms_to_rows,
)
from contract_billing.reconstruction import reconstruct_family


EXAMPLES = (
    ("F021", "PLT-CORE"),
    ("F023", "SSO-ADD"),
    ("F047", "API-10K"),
)


def main():
    data_dir = Path("data")

    with (data_dir / "answer_key.json").open(encoding="utf-8") as file:
        documents = json.load(file)["documents"]

    with (data_dir / "billing_setup.csv").open(
        newline="", encoding="utf-8"
    ) as file:
        setup_rows = list(csv.DictReader(file))

    for family_id, sku in EXAMPLES:
        print(f"\n=== {family_id} / {sku} ===")

        family_docs = [
            doc for doc in documents
            if doc["family_id"] == family_id
        ]
        terms = [
            term for term in reconstruct_family(family_docs)
            if term.sku == sku
        ]
        configured = [
            row for row in setup_rows
            if row["family_id"] == family_id and row["sku"] == sku
        ]

        print("Reconstructed terms:")
        for term in terms:
            print(
                f"  {term.start_date} to {term.end_date}: "
                f"discount={term.discount_percent.value} "
                f"({term.discount_percent.status}), "
                f"end={term.discount_end_date.value} "
                f"({term.discount_end_date.status})"
            )

        print("Configured terms:")
        for row in configured:
            print(
                f"  {row['start_date']} to {row['end_date']}: "
                f"discount={row['discount_percent']}, "
                f"end={row['discount_end_date']}"
            )

        findings = compare_billing_setup(
            reconstructed_terms_to_rows(terms),
            configured,
            fields=("discount_percent", "discount_end_date"),
        )

        print("Discount end-date findings:")
        for finding in findings:
            if finding.field == "discount_end_date":
                print(
                    f"  {finding.start_date} to {finding.end_date}: "
                    f"{finding.status}, expected={finding.expected}, "
                    f"actual={finding.actual}"
                )

        print("Recorded discount evidence:")
        for doc in family_docs:
            items = doc["fields"]["line_items"]

            for index, item in enumerate(items):
                if item["sku"] != sku:
                    continue

                relevant_fields = {
                    f"line_items[{index}].discount_percent",
                    f"line_items[{index}].discount_months",
                }

                for entry in doc["evidence"]:
                    if entry["field"] in relevant_fields:
                        print(
                            f"  {doc['doc_id']} / {entry['field']} / "
                            f"page {entry['page']}: {entry['text']}"
                        )


if __name__ == "__main__":
    main()