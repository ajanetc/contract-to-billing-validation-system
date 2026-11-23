import csv
from collections import Counter
from pathlib import Path

from contract_billing.billing.comparison import compare_billing_setup


CHECKED_FIELDS = (
    "quantity",
    "unit_price",
    "billing_frequency",
    "discount_percent",
    "discount_end_date",
)


def read_rows(path):
    with path.open(newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def main():
    data_dir = Path("data")

    expected = read_rows(data_dir / "expected_terms.csv")
    configured = read_rows(data_dir / "billing_setup.csv")

    if not expected or not configured:
        raise ValueError("Expected terms and billing setup must not be empty")

    clean_results = compare_billing_setup(
        expected,
        expected,
        fields=CHECKED_FIELDS,
    )
    results = compare_billing_setup(
        expected,
        configured,
        fields=CHECKED_FIELDS,
    )

    print(f"Reference term rows: {len(expected)}")
    print(f"Billing setup rows: {len(configured)}")
    print(f"Checked fields: {', '.join(CHECKED_FIELDS)}")
    print(f"Reference compared with itself: {len(clean_results)} findings")

    print(f"\nSetup comparison: {len(results)} findings")
    counts = Counter((result.status, result.field) for result in results)

    for (status, field), count in sorted(counts.items()):
        print(f"  {status} / {field}: {count}")

    print("\nAll comparison findings:")
    for result in results:
        print(
            f"  {result.family_id} / {result.sku} / "
            f"{result.start_date} to {result.end_date} / "
            f"{result.field} / {result.status} / "
            f"expected={result.expected}, actual={result.actual}"
        )

    # Read the planted errors only after running the comparison.
    errors = read_rows(data_dir / "planted_errors.csv")
    supported_fields = {
        "quantity",
        "unit_price",
        "billing_frequency",
        "discount_percent",
        "discount_end_date",
        "start_date",
        "end_date",
    }

    relevant = [
        error for error in errors
        if error["field"] in supported_fields
    ]

    print(f"\nPlanted errors in the currently supported fields: {len(relevant)}")
    for error in relevant:
        print(
            f"  {error['error_id']} / {error['error_type']} / "
            f"{error['family_id']} / {error['sku']} / "
            f"{error['field']} / "
            f"expected={error['expected']}, "
            f"configured={error['configured']} / "
            f"target={error['target_id']}"
        )

    print(
        "\nNote: Coverage findings represent affected date ranges, "
        "so they won't have the same field name as start/end-date errors."
    )
    print(
        "Discount end-date findings identify configuration differences; "
        "they do not calculate financial impact."
    )


if __name__ == "__main__":
    main()