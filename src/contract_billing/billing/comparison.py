"""Compare effective-dated recurring contract terms against billing setup rows.

Coverage is always checked across segment date boundaries. Callers explicitly
select which recurring fields to compare; unknown values produce ``needs_review``
findings rather than silent matches.
"""

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Literal

from ..money import to_money


DEFAULT_FIELDS = ("quantity", "unit_price")
SUPPORTED_FIELDS = {
    "quantity",
    "unit_price",
    "currency",
    "billing_frequency",
    "discount_percent",
    "discount_end_date",
}
SUPPORTED_FREQUENCIES = {"monthly", "quarterly", "annual"}
SUPPORTED_CURRENCIES = {"USD", "EUR"}


@dataclass(frozen=True)
class ComparisonResult:
    family_id: str
    sku: str
    start_date: date
    end_date: date
    field: str
    status: Literal["mismatch", "needs_review"]
    expected: str | int | Decimal | date | None
    actual: str | int | Decimal | date | None


def _date_value(raw, label):
    if type(raw) is date:
        return raw

    if not isinstance(raw, str):
        raise ValueError(f"{label} must be an ISO date")

    try:
        return date.fromisoformat(raw)
    except ValueError as error:
        raise ValueError(f"{label} must be an ISO date") from error


def _optional_date_value(raw, label):
    if raw is None or raw == "":
        return None
    return _date_value(raw, label)


def _quantity_value(raw):
    if raw is None or raw == "":
        return None

    if isinstance(raw, bool):
        raise ValueError("Invalid quantity")

    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, str) and re.fullmatch(r"\d+", raw.strip()):
        value = int(raw.strip())
    else:
        raise ValueError("Invalid quantity")

    if value <= 0:
        raise ValueError("Quantity must be positive")

    return value


def _price_value(raw):
    if raw is None or raw == "":
        return None

    return to_money(raw)


def _frequency_value(raw):
    if raw is None:
        return None

    if isinstance(raw, str):
        value = raw.strip()
        return value if value else None

    # Preserve an unsupported value for the review result.
    return str(raw)


def _currency_value(raw):
    if raw is None:
        return None

    if isinstance(raw, str):
        value = raw.strip()
        return value.upper() if value else None

    return str(raw)


def _discount_value(raw):
    if raw is None or raw == "":
        return None

    if isinstance(raw, (bool, float)):
        raise ValueError("Discount percentage must not be a float or boolean")

    try:
        value = Decimal(str(raw))
    except InvalidOperation as error:
        raise ValueError("Invalid discount percentage") from error

    if not value.is_finite() or not Decimal("0") <= value < Decimal("100"):
        raise ValueError("Discount percentage must be at least 0 and under 100")

    return value


def _selected_fields(fields):
    if fields is None:
        return DEFAULT_FIELDS

    if isinstance(fields, str):
        raise ValueError("Fields must be a sequence of field names")

    selected = tuple(fields)

    if not selected:
        raise ValueError("At least one field must be selected")

    if len(selected) != len(set(selected)):
        raise ValueError("Duplicate selected fields")

    unsupported = set(selected) - SUPPORTED_FIELDS
    if unsupported:
        raise ValueError(f"Unsupported comparison fields: {unsupported}")

    if "discount_end_date" in selected and "discount_percent" not in selected:
        raise ValueError(
            "Select discount_percent when checking discount_end_date"
        )

    return selected


def _prepare(rows, fields):
    groups = defaultdict(list)

    for row in rows:
        family_id = row.get("family_id")
        sku = row.get("sku")

        if not isinstance(family_id, str) or not family_id.strip():
            raise ValueError("A family ID is required")

        if not isinstance(sku, str) or not sku.strip():
            raise ValueError("A SKU is required")

        start = _date_value(row.get("start_date"), "start_date")
        end = _date_value(row.get("end_date"), "end_date")

        if start > end:
            raise ValueError("Start date must not be after end date")

        if end == date.max:
            raise ValueError("Maximum end date is not supported")

        prepared = {"start": start, "end": end}

        for field in fields:
            raw = row.get(field)

            if field == "quantity":
                prepared[field] = _quantity_value(raw)
            elif field == "unit_price":
                prepared[field] = _price_value(raw)
            elif field == "currency":
                prepared[field] = _currency_value(raw)
            elif field == "billing_frequency":
                prepared[field] = _frequency_value(raw)
            elif field == "discount_percent":
                prepared[field] = _discount_value(raw)
            elif field == "discount_end_date":
                prepared[field] = _optional_date_value(raw, field)

        groups[(family_id, sku)].append(prepared)

    return groups


def _discount_end_status(expected_row, actual_row):
    """Decide whether discount end dates differ or need review."""
    expected_percent = expected_row["discount_percent"]
    actual_percent = actual_row["discount_percent"]
    expected_end = expected_row["discount_end_date"]
    actual_end = actual_row["discount_end_date"]

    if expected_percent is None or actual_percent is None:
        return "needs_review"

    # An end date attached to a zero discount is inconsistent.
    if expected_percent == 0 and expected_end is not None:
        return "needs_review"

    if actual_percent == 0 and actual_end is not None:
        return "needs_review"

    # A positive discount without a known end date needs review.
    if expected_percent > 0 and expected_end is None:
        return "needs_review"

    if actual_percent > 0 and actual_end is None:
        return "needs_review"

    # If either side is zero, the percentage comparison handles the difference.
    if expected_percent == 0 or actual_percent == 0:
        return None

    if expected_end != actual_end:
        return "mismatch"

    return None


def compare_billing_setup(expected_rows, configured_rows, fields=None):
    """Compare coverage and the selected fields across effective dates."""
    selected = _selected_fields(fields)
    expected_groups = _prepare(expected_rows, selected)
    actual_groups = _prepare(configured_rows, selected)
    results = []

    for family_id, sku in sorted(set(expected_groups) | set(actual_groups)):
        expected = expected_groups[(family_id, sku)]
        actual = actual_groups[(family_id, sku)]

        boundaries = sorted({
            boundary
            for row in expected + actual
            for boundary in (
                row["start"],
                row["end"] + timedelta(days=1),
            )
        })

        for start, next_start in zip(boundaries, boundaries[1:]):
            end = next_start - timedelta(days=1)

            expected_active = [
                row for row in expected
                if row["start"] <= start <= row["end"]
            ]
            actual_active = [
                row for row in actual
                if row["start"] <= start <= row["end"]
            ]

            if not expected_active and not actual_active:
                continue

            if len(expected_active) > 1 or len(actual_active) > 1:
                results.append(ComparisonResult(
                    family_id=family_id,
                    sku=sku,
                    start_date=start,
                    end_date=end,
                    field="coverage",
                    status="needs_review",
                    expected=f"{len(expected_active)} matching rows",
                    actual=f"{len(actual_active)} matching rows",
                ))
                continue

            if not expected_active or not actual_active:
                results.append(ComparisonResult(
                    family_id=family_id,
                    sku=sku,
                    start_date=start,
                    end_date=end,
                    field="coverage",
                    status="mismatch",
                    expected="present" if expected_active else "missing",
                    actual="present" if actual_active else "missing",
                ))
                continue

            expected_row = expected_active[0]
            actual_row = actual_active[0]

            for field in selected:
                expected_value = expected_row[field]
                actual_value = actual_row[field]

                if field == "discount_end_date":
                    status = _discount_end_status(expected_row, actual_row)
                elif expected_value is None or actual_value is None:
                    status = "needs_review"
                elif field == "billing_frequency" and (
                    expected_value not in SUPPORTED_FREQUENCIES
                    or actual_value not in SUPPORTED_FREQUENCIES
                ):
                    status = "needs_review"
                elif field == "currency" and (
                    expected_value not in SUPPORTED_CURRENCIES
                    or actual_value not in SUPPORTED_CURRENCIES
                ):
                    status = "needs_review"
                elif expected_value != actual_value:
                    status = "mismatch"
                else:
                    status = None

                if status is None:
                    continue

                results.append(ComparisonResult(
                    family_id=family_id,
                    sku=sku,
                    start_date=start,
                    end_date=end,
                    field=field,
                    status=status,
                    expected=expected_value,
                    actual=actual_value,
                ))

    return results