import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

from contract_billing.billing.comparison import compare_billing_setup
from contract_billing.billing.reconstruction_adapter import (
    reconstructed_terms_to_rows,
)
from contract_billing.billing.term_frequency import frequency_for_term
from contract_billing.reconstruction import reconstruct_family


def main():
    data_dir = Path("data")

    with (data_dir / "answer_key.json").open(encoding="utf-8") as file:
        documents = json.load(file)["documents"]

    with (data_dir / "billing_setup.csv").open(
        newline="", encoding="utf-8"
    ) as file:
        setup_rows = list(csv.DictReader(file))

    docs_by_family = defaultdict(list)
    setup_by_family = defaultdict(list)

    for document in documents:
        docs_by_family[document["family_id"]].append(document)

    for row in setup_rows:
        setup_by_family[row["family_id"]].append(row)

    family_ids = sorted(set(docs_by_family) | set(setup_by_family))

    frequencies = []
    findings = []
    skipped = []
    compared = 0

    for family_id in family_ids:
        family_docs = docs_by_family[family_id]

        if not family_docs:
            skipped.append((family_id, "No answer-key documents"))
            continue

        try:
            terms = reconstruct_family(family_docs)

            if not terms:
                raise ValueError("No reconstructed terms")

            expected_rows = reconstructed_terms_to_rows(terms)
            family_frequencies = [
                frequency_for_term(term, family_docs)
                for term in terms
            ]

            for row, frequency in zip(expected_rows, family_frequencies):
                row["billing_frequency"] = frequency.value

            family_findings = compare_billing_setup(
                expected_rows,
                setup_by_family[family_id],
                fields=("billing_frequency",),
            )
        except (ValueError, KeyError, TypeError) as error:
            skipped.append(
                (family_id, f"{type(error).__name__}: {error}")
            )
            continue

        compared += 1
        frequencies.extend(family_frequencies)
        findings.extend(family_findings)

    print(f"Families compared: {compared}")
    print(f"Families skipped: {len(skipped)}")
    print(f"Term frequencies assessed: {len(frequencies)}")

    statuses = Counter(frequency.status for frequency in frequencies)
    print(f"Frequency statuses: {dict(statuses)}")

    unknown_reasons = Counter(
        frequency.reason
        for frequency in frequencies
        if frequency.status == "unknown"
    )

    print("\nUnknown frequency reasons:")
    for reason, count in sorted(unknown_reasons.items()):
        print(f"  {reason}: {count}")

    print(f"\nComparison findings: {len(findings)}")
    counts = Counter((finding.status, finding.field) for finding in findings)
    for (status, field), count in sorted(counts.items()):
        print(f"  {status} / {field}: {count}")

    for status in ("mismatch", "needs_review"):
        selected = [
            finding for finding in findings
            if finding.status == status
            and finding.field == "billing_frequency"
        ]

        print(f"\nFrequency {status}: showing up to 10 of {len(selected)}")
        for finding in selected[:10]:
            print(
                f"  {finding.family_id} / {finding.sku} / "
                f"{finding.start_date} to {finding.end_date} / "
                f"expected={finding.expected}, actual={finding.actual}"
            )

    if skipped:
        print("\nSkipped families:")
        for family_id, reason in skipped:
            print(f"  {family_id}: {reason}")

    print(
        "\nNote: This assumes each answer-key family is complete. "
        "Recorded quotes and dates have not all been verified against PDFs."
    )


if __name__ == "__main__":
    main()