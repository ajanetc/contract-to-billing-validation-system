import json
from collections import Counter
from pathlib import Path

from contract_billing.billing.term_context import extract_billing_context


def main():
    path = Path("data/answer_key.json")

    with path.open(encoding="utf-8") as file:
        documents = json.load(file)["documents"]

    contexts = [
        (doc, extract_billing_context(doc))
        for doc in documents
    ]

    print(f"Documents checked: {len(contexts)}")

    print("\nFrequency status by document type:")
    frequency_counts = Counter(
        (doc["fields"]["document_type"], context.billing_frequency.status)
        for doc, context in contexts
    )
    for (doc_type, status), count in sorted(frequency_counts.items()):
        print(f"  {doc_type} / {status}: {count}")

    print("\nCurrency status by document type:")
    currency_counts = Counter(
        (doc["fields"]["document_type"], context.currency.status)
        for doc, context in contexts
    )
    for (doc_type, status), count in sorted(currency_counts.items()):
        print(f"  {doc_type} / {status}: {count}")

    print("\nExamples from F001 and F023:")
    for doc, context in contexts:
        if doc["family_id"] not in {"F001", "F023"}:
            continue

        frequency = context.billing_frequency
        currency = context.currency

        print(
            f"  {doc['doc_id']} / {doc['fields']['document_type']} / "
            f"frequency={frequency.value} ({frequency.status}) / "
            f"currency={currency.value} ({currency.status})"
        )

    print(
        "\nNote: These are recorded answer-key quotes. "
        "This script does not verify them against the PDFs."
    )


if __name__ == "__main__":
    main()