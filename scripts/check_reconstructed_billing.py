"""Compare answer-key reconstructed terms (and optional frequencies) with billing setup."""

import argparse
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


BASE_CHECKED_FIELDS = (
    "quantity",
    "discount_percent",
    "discount_end_date",
)

MAX_EXAMPLES = 10


def read_csv(path):
    with path.open(newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Check reconstructed answer-key terms against billing_setup.csv."
    )
    parser.add_argument(
        "--include-frequency",
        action="store_true",
        help="Also assess and compare billing_frequency.",
    )
    parser.add_argument(
        "--frequency-only",
        action="store_true",
        help="Assess and compare only billing_frequency (plus coverage).",
    )
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    data_dir = Path("data")

    with (data_dir / "answer_key.json").open(encoding="utf-8") as file:
        documents = json.load(file)["documents"]

    setup_rows = read_csv(data_dir / "billing_setup.csv")

    docs_by_family = defaultdict(list)
    setup_by_family = defaultdict(list)

    for document in documents:
        docs_by_family[document["family_id"]].append(document)

    for row in setup_rows:
        setup_by_family[row["family_id"]].append(row)

    family_ids = sorted(set(docs_by_family) | set(setup_by_family))
    check_frequency = args.include_frequency or args.frequency_only
    if args.frequency_only:
        checked_fields = ("billing_frequency",)
    elif args.include_frequency:
        checked_fields = BASE_CHECKED_FIELDS + ("billing_frequency",)
    else:
        checked_fields = BASE_CHECKED_FIELDS

    findings = []
    frequencies = []
    skipped = []
    compared_families = 0
    reconstructed_segments = 0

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

            if check_frequency:
                family_frequencies = [
                    frequency_for_term(term, family_docs)
                    for term in terms
                ]
                for row, frequency in zip(expected_rows, family_frequencies):
                    row["billing_frequency"] = frequency.value
            else:
                family_frequencies = []

            family_findings = compare_billing_setup(
                expected_rows,
                setup_by_family[family_id],
                fields=checked_fields,
            )
        except (ValueError, KeyError, TypeError) as error:
            skipped.append(
                (family_id, f"{type(error).__name__}: {error}")
            )
            continue

        reconstructed_segments += len(terms)
        compared_families += 1
        frequencies.extend(family_frequencies)
        findings.extend(family_findings)

    print(f"Families compared: {compared_families}")
    print(f"Families skipped: {len(skipped)}")
    print(f"Reconstructed term segments compared: {reconstructed_segments}")
    print(f"Checked fields: {', '.join(checked_fields)}")
    print("Coverage is also checked.")

    if check_frequency:
        statuses = Counter(frequency.status for frequency in frequencies)
        print(f"\nTerm frequencies assessed: {len(frequencies)}")
        print(f"Frequency statuses: {dict(statuses)}")
        unknown_reasons = Counter(
            frequency.reason
            for frequency in frequencies
            if frequency.status == "unknown"
        )
        print("Unknown frequency reasons:")
        for reason, count in sorted(unknown_reasons.items()):
            print(f"  {reason}: {count}")

    print(f"\nFindings: {len(findings)}")
    counts = Counter((finding.status, finding.field) for finding in findings)
    for (status, field), count in sorted(counts.items()):
        print(f"  {status} / {field}: {count}")

    for status in ("mismatch", "needs_review"):
        selected = [
            finding for finding in findings
            if finding.status == status
        ]

        print(
            f"\n{status}: showing {min(MAX_EXAMPLES, len(selected))} "
            f"of {len(selected)}"
        )

        for finding in selected[:MAX_EXAMPLES]:
            print(
                f"  {finding.family_id} / {finding.sku} / "
                f"{finding.start_date} to {finding.end_date} / "
                f"{finding.field} / "
                f"expected={finding.expected}, actual={finding.actual}"
            )

    if args.include_frequency:
        for status in ("mismatch", "needs_review"):
            freq_selected = [
                finding for finding in findings
                if finding.status == status
                and finding.field == "billing_frequency"
            ]
            print(
                f"\nFrequency {status}: showing "
                f"{min(MAX_EXAMPLES, len(freq_selected))} of {len(freq_selected)}"
            )
            for finding in freq_selected[:MAX_EXAMPLES]:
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
        "\nNote: This uses answer-key document records as reconstruction "
        "input, not saved AI extractions."
    )
    print(
        "Quotes and their meaning have not all been verified against PDFs. "
        "Findings and unknowns require review."
    )


if __name__ == "__main__":
    main()
