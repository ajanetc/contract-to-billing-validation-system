"""Extract evidenced billing frequency and currency context from one document.

Verifies that recorded frequency and currency values match unambiguous English
or Spanish tokens in their supporting evidence quotes. PDF page verification and
cross-document inheritance are handled by downstream validation modules.
"""

import re
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class SourcedText:
    value: str | None
    status: Literal["explicit", "inherited", "unknown"]
    source_document: str | None = None
    quote: str | None = None
    page: int | None = None
    reason: str | None = None


@dataclass(frozen=True)
class BillingContext:
    billing_frequency: SourcedText
    currency: SourcedText


FREQUENCY_QUOTES = {
    "monthly": "monthly",
    "mensual": "monthly",
    "quarterly": "quarterly",
    "trimestral": "quarterly",
    "annual": "annual",
    "annually": "annual",
    "anual": "annual",
}

SUPPORTED_CURRENCIES = {"USD", "EUR"}

_FREQUENCY_PATTERN = re.compile(
    r"\b(" + "|".join(sorted(FREQUENCY_QUOTES, key=len, reverse=True)) + r")\b",
    flags=re.IGNORECASE,
)
_CURRENCY_PATTERN = re.compile(
    r"(?<![A-Za-z])(" + "|".join(sorted(SUPPORTED_CURRENCIES)) + r")(?![A-Za-z])",
    flags=re.IGNORECASE,
)


def _unknown(reason):
    return SourcedText(
        value=None,
        status="unknown",
        reason=reason,
    )


def _extract_field(document, field):
    raw_value = document["fields"].get(field)

    if not isinstance(raw_value, str) or not raw_value.strip():
        return _unknown(f"Missing or invalid {field} value")

    matches = [
        entry for entry in document["evidence"]
        if entry.get("field") == field
    ]

    if len(matches) != 1:
        return _unknown(f"Expected one evidence entry for {field}")

    entry = matches[0]
    quote = entry.get("text")
    page = entry.get("page")

    if (
        not isinstance(quote, str)
        or not quote.strip()
        or isinstance(page, bool)
        or not isinstance(page, int)
        or page < 1
    ):
        return _unknown(f"Invalid evidence for {field}")

    if field == "billing_frequency":
        value = raw_value.strip().lower()
        if value not in {"monthly", "quarterly", "annual"}:
            return _unknown("Unsupported billing frequency")

        quoted_values = {
            FREQUENCY_QUOTES[token.lower()]
            for token in _FREQUENCY_PATTERN.findall(quote)
        }
        if quoted_values != {value}:
            return _unknown("Frequency quote does not match value")

    elif field == "currency":
        value = raw_value.strip().upper()
        if value not in SUPPORTED_CURRENCIES:
            return _unknown("Unsupported currency")

        quoted_values = {
            token.upper() for token in _CURRENCY_PATTERN.findall(quote)
        }
        if quoted_values != {value}:
            return _unknown("Currency quote does not match value")

    else:
        raise ValueError(f"Unsupported context field: {field}")

    return SourcedText(
        value=value,
        status="explicit",
        source_document=document["doc_id"],
        quote=quote,
        page=page,
    )


def extract_billing_context(document):
    """Return frequency and currency recorded for one document."""
    if not isinstance(document, dict):
        raise ValueError("Document must be a dictionary")

    doc_id = document.get("doc_id")
    fields = document.get("fields")
    evidence = document.get("evidence")

    if not isinstance(doc_id, str) or not doc_id.strip():
        raise ValueError("Document ID is required")

    if not isinstance(fields, dict):
        raise ValueError("Document fields must be a dictionary")

    if not isinstance(evidence, list) or any(
        not isinstance(entry, dict) for entry in evidence
    ):
        raise ValueError("Document evidence must be a list of entries")

    return BillingContext(
        billing_frequency=_extract_field(document, "billing_frequency"),
        currency=_extract_field(document, "currency"),
    )