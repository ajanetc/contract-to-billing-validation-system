import csv
from collections import Counter
from pathlib import Path

from contract_billing.billing.one_time_comparison import (
    compare_one_time_items,
)


def read_rows(path):
    with path.open(newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def main():
    data_dir = Path("data")

    schedule = read_rows(data_dir / "expected_schedule.csv")
    configured = read_rows(data_dir / "billing_one_time_items.csv")

    if not schedule:
        raise ValueError("Expected schedule is empty")

    expected_one_time = [
        row for row in schedule
        if row["charge_type"] in ("fee", "credit")
    ]

    # Run the comparison before reading the planted-error labels.
    findings = compare_one_time_items(schedule, configured)

    print(f"Expected one-time entries: {len(expected_one_time)}")
    print(f"Configured one-time items: {len(configured)}")

    expected_counts = Counter(row["charge_type"] for row in expected_one_time)
    configured_counts = Counter(row["kind"] for row in configured)

    print(f"Expected by type: {dict(expected_counts)}")
    print(f"Configured by type: {dict(configured_counts)}")
    print(f"\nComparison findings: {len(findings)}")

    counts = Counter((finding.status, finding.field) for finding in findings)
    for (status, field), count in sorted(counts.items()):
        print(f"  {status} / {field}: {count}")

    print("\nAll one-time comparison findings:")
    for finding in findings:
        print(
            f"  {finding.family_id} / {finding.kind} / "
            f"{finding.description} / {finding.field} / {finding.status} / "
            f"expected={finding.expected}, actual={finding.actual} / "
            f"period={finding.period_start} to {finding.period_end} / "
            f"charge_date={finding.charge_date} / "
            f"reason={finding.reason}"
        )

    errors = read_rows(data_dir / "planted_errors.csv")
    dropped_credits = [
        error for error in errors
        if error["error_type"] == "credit_not_applied"
    ]

    print(f"\nPlanted missing credits: {len(dropped_credits)}")
    for error in dropped_credits:
        print(
            f"  {error['error_id']} / {error['family_id']} / "
            f"expected={error['expected']} / target={error['target_id']}"
        )

    print(
        "\nNote: A missing match may reflect a different description "
        "or charge date, not necessarily an omitted item."
    )


if __name__ == "__main__":
    main()