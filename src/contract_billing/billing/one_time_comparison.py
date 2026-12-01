"""Compare expected or extracted one-time fees and credits against setup items.

Supports both schedule-period reconciliation (``compare_one_time_items``) and
direct comparison from AI-extracted one-time charges
(``compare_extracted_one_time_items``), routing missing structured charge dates
to ``needs_review`` rather than inventing timing.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Literal

from ..money import to_money


@dataclass(frozen=True)
class OneTimeFinding:
    family_id: str
    kind: str
    description: str
    field: str
    status: Literal["mismatch", "needs_review"]
    expected: object = None
    actual: object = None
    period_start: date | None = None
    period_end: date | None = None
    charge_date: date | None = None
    reason: str = ""


def _required_text(row, field):
    value = row.get(field)

    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing or invalid {field}")

    return value.strip()


def _required_date(row, field):
    value = row.get(field)

    if not isinstance(value, str):
        raise ValueError(f"Missing or invalid {field}")

    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise ValueError(f"Invalid {field}: {value!r}") from error


def _required_amount(row):
    value = row.get("amount")

    if value is None or isinstance(value, (bool, float)):
        raise ValueError("Missing or invalid amount")

    return to_money(value)


def _prepare_expected(rows):
    prepared = []

    for row in rows:
        kind = _required_text(row, "charge_type")

        # The schedule also contains recurring lines, which are outside
        # this one-time-item comparison.
        if kind == "recurring":
            continue

        if kind not in {"fee", "credit"}:
            raise ValueError(f"Unsupported expected charge type: {kind}")

        start = _required_date(row, "period_start")
        end = _required_date(row, "period_end")

        if start > end:
            raise ValueError("Expected billing period has an invalid date range")

        amount = _required_amount(row)

        if kind == "fee" and amount <= 0:
            raise ValueError("Expected fee amount must be positive")

        if kind == "credit" and amount >= 0:
            raise ValueError("Expected credit amount must be negative")

        prepared.append(
            {
                "family_id": _required_text(row, "family_id"),
                "kind": kind,
                "description": _required_text(row, "description"),
                "period_start": start,
                "period_end": end,
                "amount": amount,
                "currency": _required_text(row, "currency"),
            }
        )

    return prepared


def _prepare_configured(rows):
    prepared = []
    seen_ids = set()

    for row in rows:
        item_id = _required_text(row, "item_id")

        if item_id in seen_ids:
            raise ValueError(f"Duplicate configured item ID: {item_id}")
        seen_ids.add(item_id)

        kind = _required_text(row, "kind")
        if kind not in {"fee", "credit"}:
            raise ValueError(f"Unsupported configured item kind: {kind}")

        amount = _required_amount(row)
        if amount <= 0:
            raise ValueError("Configured one-time amount must be positive")

        prepared.append(
            {
                "item_id": item_id,
                "family_id": _required_text(row, "family_id"),
                "kind": kind,
                "description": _required_text(row, "description"),
                "charge_date": _required_date(row, "charge_date"),
                "amount": amount,
                "currency": _required_text(row, "currency"),
            }
        )

    return prepared


def _key(item):
    return item["family_id"], item["kind"], item["description"]


def _has_overlapping_periods(items):
    ordered = sorted(items, key=lambda item: item["period_start"])

    for previous, current in zip(ordered, ordered[1:]):
        if current["period_start"] <= previous["period_end"]:
            return True

    return False


def compare_one_time_items(expected_rows, configured_rows):
    """Return findings for expected schedule entries and configured items.

    Expected rows may include recurring schedule entries; those are skipped.
    Invalid input raises ValueError rather than being treated as a match.
    """
    expected = _prepare_expected(expected_rows)
    configured = _prepare_configured(configured_rows)

    expected_groups = defaultdict(list)
    configured_groups = defaultdict(list)

    for item in expected:
        expected_groups[_key(item)].append(item)

    for item in configured:
        configured_groups[_key(item)].append(item)

    findings = []

    for key in sorted(set(expected_groups) | set(configured_groups)):
        family_id, kind, description = key
        expected_items = expected_groups[key]
        configured_items = configured_groups[key]

        if _has_overlapping_periods(expected_items):
            findings.append(
                OneTimeFinding(
                    family_id=family_id,
                    kind=kind,
                    description=description,
                    field="coverage",
                    status="needs_review",
                    expected=len(expected_items),
                    actual=len(configured_items),
                    reason="Expected billing periods overlap",
                )
            )
            continue

        matches = {}
        ambiguous = False

        for index, expected_item in enumerate(expected_items):
            candidates = [
                item for item in configured_items
                if (
                    expected_item["period_start"]
                    <= item["charge_date"]
                    <= expected_item["period_end"]
                )
            ]

            if len(candidates) > 1:
                ambiguous = True

            matches[index] = candidates

        if ambiguous:
            findings.append(
                OneTimeFinding(
                    family_id=family_id,
                    kind=kind,
                    description=description,
                    field="coverage",
                    status="needs_review",
                    expected=len(expected_items),
                    actual=len(configured_items),
                    reason="Multiple configured items match an expected period",
                )
            )
            continue

        matched_ids = set()

        for index, expected_item in enumerate(expected_items):
            candidates = matches[index]
            start = expected_item["period_start"]
            end = expected_item["period_end"]

            if not candidates:
                findings.append(
                    OneTimeFinding(
                        family_id=family_id,
                        kind=kind,
                        description=description,
                        field="coverage",
                        status="mismatch",
                        expected="present",
                        actual="missing",
                        period_start=start,
                        period_end=end,
                        reason="No configured item matches this expected period",
                    )
                )
                continue

            actual_item = candidates[0]
            matched_ids.add(actual_item["item_id"])

            if expected_item["currency"] != actual_item["currency"]:
                findings.append(
                    OneTimeFinding(
                        family_id=family_id,
                        kind=kind,
                        description=description,
                        field="currency",
                        status="mismatch",
                        expected=expected_item["currency"],
                        actual=actual_item["currency"],
                        period_start=start,
                        period_end=end,
                        charge_date=actual_item["charge_date"],
                        reason="Currencies differ; amounts were not compared",
                    )
                )
                continue

            # Setup credits are positive, while schedule credits are negative.
            actual_amount = actual_item["amount"]
            if kind == "credit":
                actual_amount = -actual_amount

            if expected_item["amount"] != actual_amount:
                findings.append(
                    OneTimeFinding(
                        family_id=family_id,
                        kind=kind,
                        description=description,
                        field="amount",
                        status="mismatch",
                        expected=expected_item["amount"],
                        actual=actual_amount,
                        period_start=start,
                        period_end=end,
                        charge_date=actual_item["charge_date"],
                    )
                )

        for actual_item in configured_items:
            if actual_item["item_id"] not in matched_ids:
                findings.append(
                    OneTimeFinding(
                        family_id=family_id,
                        kind=kind,
                        description=description,
                        field="coverage",
                        status="mismatch",
                        expected="missing",
                        actual="present",
                        charge_date=actual_item["charge_date"],
                        reason="No expected item matches this configured item",
                    )
                )

    return findings


def _prepare_extracted_one_time(rows):
    prepared = []

    for row in rows:
        kind = _required_text(row, "kind")
        if kind not in {"fee", "credit"}:
            raise ValueError(f"Unsupported extracted item kind: {kind}")

        amount = _required_amount(row)
        if amount <= 0:
            raise ValueError("Extracted one-time amount must be positive")

        raw_currency = row.get("currency")
        if raw_currency is None or raw_currency == "":
            currency = None
        elif isinstance(raw_currency, str) and raw_currency.strip():
            currency = raw_currency.strip().upper()
        else:
            raise ValueError("Invalid currency on extracted one-time item")

        prepared.append(
            {
                "family_id": _required_text(row, "family_id"),
                "kind": kind,
                "description": _required_text(row, "description"),
                "amount": amount,
                "currency": currency,
            }
        )

    return prepared


def compare_extracted_one_time_items(extracted_rows, configured_rows):
    """Compare extracted one-time items against configured items.

    Extracted items lack a structured charge_date field, so matched items route
    charge timing to needs_review without inventing a date.
    """
    expected = _prepare_extracted_one_time(extracted_rows)
    configured = _prepare_configured(configured_rows)

    expected_groups = defaultdict(list)
    configured_groups = defaultdict(list)

    for item in expected:
        expected_groups[_key(item)].append(item)

    for item in configured:
        configured_groups[_key(item)].append(item)

    unmatched_expected_kinds = {
        (family_id, kind)
        for (family_id, kind, desc), items in expected_groups.items()
        if items and not configured_groups[(family_id, kind, desc)]
    }
    unmatched_configured_kinds = {
        (family_id, kind)
        for (family_id, kind, desc), items in configured_groups.items()
        if items and not expected_groups[(family_id, kind, desc)]
    }
    ambiguous_description_kinds = (
        unmatched_expected_kinds & unmatched_configured_kinds
    )

    findings = []

    for key in sorted(set(expected_groups) | set(configured_groups)):
        family_id, kind, description = key
        expected_items = expected_groups[key]
        configured_items = configured_groups[key]

        if len(expected_items) > 1 or len(configured_items) > 1:
            findings.append(
                OneTimeFinding(
                    family_id=family_id,
                    kind=kind,
                    description=description,
                    field="coverage",
                    status="needs_review",
                    expected=len(expected_items),
                    actual=len(configured_items),
                    reason="Multiple one-time items share the same description",
                )
            )
            continue

        if expected_items and not configured_items:
            ambiguous = (family_id, kind) in ambiguous_description_kinds
            findings.append(
                OneTimeFinding(
                    family_id=family_id,
                    kind=kind,
                    description=description,
                    field="coverage",
                    status="needs_review" if ambiguous else "mismatch",
                    expected="present",
                    actual="missing",
                    reason=(
                        "Unmatched extracted and configured items of the same "
                        "kind have different descriptions"
                        if ambiguous
                        else "No configured item matches this extracted item"
                    ),
                )
            )
            continue

        if configured_items and not expected_items:
            actual_item = configured_items[0]
            ambiguous = (family_id, kind) in ambiguous_description_kinds
            findings.append(
                OneTimeFinding(
                    family_id=family_id,
                    kind=kind,
                    description=description,
                    field="coverage",
                    status="needs_review" if ambiguous else "mismatch",
                    expected="missing",
                    actual="present",
                    charge_date=actual_item["charge_date"],
                    reason=(
                        "Unmatched extracted and configured items of the same "
                        "kind have different descriptions"
                        if ambiguous
                        else "No extracted item matches this configured item"
                    ),
                )
            )
            continue

        expected_item = expected_items[0]
        actual_item = configured_items[0]

        if expected_item["currency"] is None:
            findings.append(
                OneTimeFinding(
                    family_id=family_id,
                    kind=kind,
                    description=description,
                    field="currency",
                    status="needs_review",
                    expected=None,
                    actual=actual_item["currency"],
                    charge_date=actual_item["charge_date"],
                    reason="Extracted item currency is unknown",
                )
            )
        elif expected_item["currency"] != actual_item["currency"]:
            findings.append(
                OneTimeFinding(
                    family_id=family_id,
                    kind=kind,
                    description=description,
                    field="currency",
                    status="mismatch",
                    expected=expected_item["currency"],
                    actual=actual_item["currency"],
                    charge_date=actual_item["charge_date"],
                    reason="Currencies differ; amounts were not compared",
                )
            )
        else:
            expected_signed = (
                -expected_item["amount"]
                if kind == "credit"
                else expected_item["amount"]
            )
            actual_signed = (
                -actual_item["amount"]
                if kind == "credit"
                else actual_item["amount"]
            )

            if expected_signed != actual_signed:
                findings.append(
                    OneTimeFinding(
                        family_id=family_id,
                        kind=kind,
                        description=description,
                        field="amount",
                        status="mismatch",
                        expected=expected_signed,
                        actual=actual_signed,
                        charge_date=actual_item["charge_date"],
                    )
                )

        findings.append(
            OneTimeFinding(
                family_id=family_id,
                kind=kind,
                description=description,
                field="charge_date",
                status="needs_review",
                expected=None,
                actual=actual_item["charge_date"],
                charge_date=actual_item["charge_date"],
                reason=(
                    "Extracted one-time charge has no structured charge_date"
                ),
            )
        )

    return findings