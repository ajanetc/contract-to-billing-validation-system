import csv
import json
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from contract_billing.reconstruction import reconstruct_family


def main():
    data_dir = Path("data")

    with (data_dir / "answer_key.json").open(encoding="utf-8") as file:
        answer_key = json.load(file)

    documents = defaultdict(list)
    for document in answer_key["documents"]:
        documents[document["family_id"]].append(document)

    reference = defaultdict(Counter)
    with (data_dir / "expected_terms.csv").open(
        newline="", encoding="utf-8"
    ) as file:
        for row in csv.DictReader(file):
            segment = (
                row["sku"],
                row["start_date"],
                row["end_date"],
                int(row["quantity"]),
                Decimal(row["unit_price"]),
            )
            reference[row["family_id"]][segment] += 1

    matches = []
    mismatches = []
    blocked = []

    for family_id in sorted(set(documents) | set(reference)):
        try:
            terms = reconstruct_family(documents[family_id])
            actual = Counter(
                (
                    term.sku,
                    term.start_date.isoformat(),
                    term.end_date.isoformat(),
                    term.quantity.value,
                    term.unit_price.value,
                )
                for term in terms
            )

            if actual == reference[family_id]:
                matches.append(family_id)
            else:
                mismatches.append(family_id)

        except Exception as error:
            blocked.append(
                (family_id, f"{type(error).__name__}: {error}")
            )

    print(f"Families matching reference: {len(matches)}")
    print(f"Families with differences: {len(mismatches)}")
    for family_id in mismatches:
        print(f"  Difference: {family_id}")

    print(f"Families not reconstructed: {len(blocked)}")
    for family_id, reason in blocked:
        print(f"  {family_id}: {reason}")


if __name__ == "__main__":
    main()