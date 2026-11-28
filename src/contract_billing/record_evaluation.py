"""Compare extracted line items and charges with the answer key."""

from collections import defaultdict
from decimal import Decimal


def _value(field):
    """Get a value from an evidence wrapper, or return None."""
    if field is None:
        return None
    return field["value"]


def _compare(predicted, expected, numeric=False):
    """Classify one field comparison."""
    if expected is None and predicted is None:
        return "not_applicable"
    if predicted is None:
        return "missing"
    if expected is None:
        return "incorrect"

    if numeric:
        return (
            "correct"
            if Decimal(str(predicted)) == Decimal(str(expected))
            else "incorrect"
        )

    return "correct" if predicted == expected else "incorrect"


def _score_records(predicted, expected, key_fields, fields, numeric_fields):
    predicted_groups = defaultdict(list)
    expected_groups = defaultdict(list)

    for record in predicted:
        key = tuple(_value(record[field]) for field in key_fields)
        predicted_groups[key].append(record)

    for record in expected:
        key = tuple(record[field] for field in key_fields)
        expected_groups[key].append(record)

    result = {
        "field_scores": [],
        "missing_records": [],
        "unexpected_records": [],
        "ambiguous_records": [],
    }

    sort_key = lambda k: tuple("" if part is None else str(part) for part in k)
    for key in sorted(set(predicted_groups) | set(expected_groups), key=sort_key):
        actual_records = predicted_groups[key]
        expected_records = expected_groups[key]
        label = " | ".join(str(part) for part in key)

        if not expected_records:
            result["unexpected_records"].append(label)
            continue

        # Don't guess how to pair repeated identifiers, but still emit scores
        # for every expected record so ground-truth denominators stay fixed.
        if len(actual_records) > 1 or len(expected_records) > 1:
            result["ambiguous_records"].append(label)
            for expected_record in expected_records:
                for field in fields:
                    expected_value = expected_record[field]
                    is_na = expected_value is None
                    result["field_scores"].append(
                        {
                            "record": label,
                            "field": field,
                            "predicted": None if is_na else "<ambiguous>",
                            "expected": expected_value,
                            "status": "not_applicable" if is_na else "incorrect",
                        }
                    )
            continue

        expected_record = expected_records[0]
        actual_record = actual_records[0] if actual_records else None

        if actual_record is None:
            result["missing_records"].append(label)

        for field in fields:
            predicted_value = (
                _value(actual_record[field])
                if actual_record is not None
                else None
            )
            expected_value = expected_record[field]

            result["field_scores"].append(
                {
                    "record": label,
                    "field": field,
                    "predicted": predicted_value,
                    "expected": expected_value,
                    "status": _compare(
                        predicted_value,
                        expected_value,
                        numeric=field in numeric_fields,
                    ),
                }
            )

    return result


def score_line_items(extracted_items, expected_items):
    """Match product lines by SKU and compare their fields."""
    predicted = [
        item.model_dump(mode="json") for item in extracted_items
    ]

    return _score_records(
        predicted=predicted,
        expected=expected_items,
        key_fields=("sku",),
        fields=(
            "sku",
            "description",
            "quantity",
            "unit_price",
            "discount_percent",
            "discount_months",
        ),
        numeric_fields={"unit_price", "discount_percent"},
    )


def score_one_time_charges(extracted_charges, expected_charges):
    """Match one-time charges by kind and description."""
    predicted = [
        charge.model_dump(mode="json") for charge in extracted_charges
    ]

    return _score_records(
        predicted=predicted,
        expected=expected_charges,
        key_fields=("kind", "description"),
        fields=("kind", "description", "amount"),
        numeric_fields={"amount"},
    )