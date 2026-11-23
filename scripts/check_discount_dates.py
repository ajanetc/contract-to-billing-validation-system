import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

from contract_billing.reconstruction import reconstruct_family


def main():
    data_dir = Path("data")

    with (data_dir / "answer_key.json").open(encoding="utf-8") as file:
        answer_key = json.load(file)

    families = defaultdict(list)
    for document in answer_key["documents"]:
        families[document["family_id"]].append(document)

    reference = defaultdict(list)
    with (data_dir / "expected_terms.csv").open(
        newline="", encoding="utf-8"
    ) as file:
        for row in csv.DictReader(file):
            key = (
                row["family_id"],
                row["sku"],
                row["start_date"],
                row["end_date"],
            )
            reference[key].append(row)

    counts = Counter()
    mismatches = []
    unmatched = []
    blocked = []

    for family_id, documents in sorted(families.items()):
        try:
            terms = reconstruct_family(documents)
        except Exception as error:
            blocked.append((family_id, f"{type(error).__name__}: {error}"))
            continue

        for term in terms:
            percent = term.discount_percent.value
            end = term.discount_end_date

            if percent is None:
                counts["discount percentage unknown"] += 1
            elif percent == 0:
                counts["zero discount with recorded evidence"] += 1
            elif end.status == "derived":
                counts["positive discount with derived end date"] += 1
            else:
                counts["positive discount with unknown end date"] += 1

            if end.status != "derived":
                continue

            key = (
                family_id,
                term.sku,
                term.start_date.isoformat(),
                term.end_date.isoformat(),
            )
            rows = reference[key]

            if len(rows) != 1:
                unmatched.append(key)
                continue

            expected = rows[0]["discount_end_date"]
            actual = end.value.isoformat()

            if actual != expected:
                mismatches.append((key, actual, expected))

    print("Reconstructed term segments:")
    for label, count in sorted(counts.items()):
        print(f"  {label}: {count}")

    print(f"\nDerived dates with reference differences: {len(mismatches)}")
    for key, actual, expected in mismatches:
        print(f"  {key}: derived={actual}, reference={expected}")

    print(f"Derived dates without exactly one reference row: {len(unmatched)}")
    for key in unmatched:
        print(f"  {key}")

    print(f"Families not reconstructed: {len(blocked)}")
    for family_id, reason in blocked:
        print(f"  {family_id}: {reason}")


if __name__ == "__main__":
    main()