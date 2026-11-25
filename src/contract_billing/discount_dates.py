"""Conservative discount-end-date derivation for the prototype.

This checks recorded evidence formats, not whether quotes appear in the PDF
or whether they fully support the contractual interpretation.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal

from .dates import add_months


@dataclass(frozen=True)
class EvidenceSource:
    document_id: str
    field: str
    quote: str
    page: int


@dataclass(frozen=True)
class SourcedDate:
    value: date | None
    status: Literal["derived", "unknown", "not_applicable"]
    sources: tuple[EvidenceSource, ...] = ()


SPANISH_MONTHS = {
    "enero": 1,
    "febrero": 2,
    "marzo": 3,
    "abril": 4,
    "mayo": 5,
    "junio": 6,
    "julio": 7,
    "agosto": 8,
    "septiembre": 9,
    "octubre": 10,
    "noviembre": 11,
    "diciembre": 12,
}


def _evidence_source(document, field):
    matches = [
        entry for entry in document["evidence"]
        if entry["field"] == field
    ]

    if len(matches) > 1:
        raise ValueError(f"Multiple evidence entries for {field}")

    if not matches:
        return None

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
        raise ValueError(f"Invalid evidence for {field}")

    return EvidenceSource(
        document_id=document["doc_id"],
        field=field,
        quote=quote,
        page=page,
    )


_RELATIVE_WORD_DAYS = {
    "thirty": 30,
    "treinta": 30,
    "forty-five": 45,
    "cuarenta y cinco": 45,
}


def _date_from_supported_quote(quote):
    """Parse an exact ISO or supported English/Spanish date quote."""
    text = quote.strip()

    try:
        return date.fromisoformat(text)
    except ValueError:
        pass

    for date_format in ("%B %d, %Y", "%d %B %Y"):
        try:
            return datetime.strptime(text, date_format).date()
        except ValueError:
            continue

    spanish = _spanish_date_from_quote(text)
    if spanish is not None:
        return spanish

    effective_spanish = re.fullmatch(
        r"entra en vigor el (.+)",
        text,
        flags=re.IGNORECASE,
    )
    if effective_spanish is not None:
        return _spanish_date_from_quote(effective_spanish.group(1))

    return None


def _relative_days_from_quote(quote):
    """Parse supported English or Spanish relative service-start wording."""
    text = quote.strip()
    patterns = (
        r"([a-z0-9-]+)\s+days after the effective date",
        r"(?:el plazo de suscripci[oó]n comienza\s+)?([a-z0-9-]+(?:\s+y\s+[a-z]+)?)\s+d[ií]as despu[eé]s de la fecha de entrada en vigor",
    )

    for pattern in patterns:
        match = re.fullmatch(pattern, text, flags=re.IGNORECASE)
        if match is None:
            continue

        token = " ".join(match.group(1).lower().split())
        if token.isdigit():
            return int(token)
        if token in _RELATIVE_WORD_DAYS:
            return _RELATIVE_WORD_DAYS[token]

    return None


def _spanish_date_from_quote(quote):
    """Parse an exact Spanish date such as '15 de agosto de 2026'."""
    match = re.fullmatch(
        r"(\d{1,2}) de ([a-z]+) de (\d{4})",
        quote.strip(),
        flags=re.IGNORECASE,
    )

    if match is None:
        return None

    day = int(match.group(1))
    month = SPANISH_MONTHS.get(match.group(2).lower())
    year = int(match.group(3))

    if month is None:
        return None

    try:
        return date(year, month, day)
    except ValueError:
        return None


def _supported_start_sources(document, start_date):
    """Return sources for a supported start date, or None if unknown."""
    start_source = _evidence_source(document, "service_start_date")

    if start_source is None:
        return None

    # Exact ISO service-start quote.
    if start_source.quote.strip() == start_date.isoformat():
        return (start_source,)

    # Exact Spanish calendar date that agrees with the recorded start.
    if _spanish_date_from_quote(start_source.quote) == start_date:
        return (start_source,)

    # Supported English or Spanish relative-date wording.
    quoted_days = _relative_days_from_quote(start_source.quote)
    if quoted_days is None:
        return None

    recorded_days = document["fields"].get("relative_service_start_days")
    if recorded_days is not None and recorded_days != quoted_days:
        return None

    effective_source = _evidence_source(document, "effective_date")
    if effective_source is None:
        return None

    try:
        effective_date = date.fromisoformat(
            document["fields"]["effective_date"]
        )
    except (KeyError, TypeError, ValueError):
        return None

    quoted_effective_date = _date_from_supported_quote(
        effective_source.quote
    )

    if quoted_effective_date != effective_date:
        return None

    if effective_date + timedelta(days=quoted_days) != start_date:
        return None

    return (effective_source, start_source)


def _derive_full_term_end(document, index, start_date, discount_percent):
    discount_source = _evidence_source(
        document, f"line_items[{index}].discount_percent"
    )
    duration_source = _evidence_source(
        document, f"line_items[{index}].discount_months"
    )
    end_source = _evidence_source(document, "term_end_date")

    # A separate month-duration quote needs review; don't ignore it.
    if duration_source is not None:
        return SourcedDate(value=None, status="unknown")

    if discount_source is None or end_source is None:
        return SourcedDate(value=None, status="unknown")

    match = re.fullmatch(
        r"(\d+(?:\.\d+)?)%\s+for the full term",
        discount_source.quote.strip(),
        flags=re.IGNORECASE,
    )

    if match is None or Decimal(match.group(1)) != discount_percent:
        return SourcedDate(value=None, status="unknown")

    try:
        term_end = date.fromisoformat(
            document["fields"]["term_end_date"]
        )
    except (KeyError, TypeError, ValueError):
        return SourcedDate(value=None, status="unknown")

    quoted_end = _date_from_supported_quote(end_source.quote)

    if quoted_end != term_end:
        return SourcedDate(value=None, status="unknown")

    if term_end < start_date:
        raise ValueError("Term end is before the service start")

    return SourcedDate(
        value=term_end,
        status="derived",
        sources=(discount_source, end_source),
    )


def _duration_matches(quote, months, discount_source, discount_percent):
    """Check the supported English or Spanish duration wording."""
    english = re.fullmatch(
        r"for the first (\d+) months?",
        quote.strip(),
        flags=re.IGNORECASE,
    )

    if english is not None:
        return int(english.group(1)) == months

    spanish = re.fullmatch(
        r"(?:con un descuento del (\d+(?:[.,]\d+)?)\s*%\s+)?durante los primeros (\d+) meses",
        quote.strip(),
        flags=re.IGNORECASE,
    )

    if spanish is None or int(spanish.group(2)) != months:
        return False

    if spanish.group(1) is not None:
        inline_percent = Decimal(spanish.group(1).replace(",", "."))
        if inline_percent != discount_percent:
            return False

    # For this Spanish case, require a matching percentage quote as well.
    # Wording that includes additional conditions remains unknown.
    if discount_source is None:
        return False

    percent_match = re.fullmatch(
        r"(?:con un descuento del\s+)?(\d+(?:[.,]\d+)?)\s*%(?:\s+durante los primeros (\d+) meses)?",
        discount_source.quote.strip(),
        flags=re.IGNORECASE,
    )

    if percent_match is None:
        return False

    if (
        percent_match.group(2) is not None
        and int(percent_match.group(2)) != months
    ):
        return False

    quoted_percent = Decimal(percent_match.group(1).replace(",", "."))
    return quoted_percent == discount_percent


def derive_discount_end_date(document, index, start_date, discount_percent):
    """Derive an end date for supported, evidenced discount durations."""
    if discount_percent is None:
        return SourcedDate(value=None, status="unknown")

    if discount_percent == Decimal("0"):
        return SourcedDate(value=None, status="not_applicable")

    item = document["fields"]["line_items"][index]
    months = item.get("discount_months")

    if months is None:
        return _derive_full_term_end(
            document, index, start_date, discount_percent
        )

    if isinstance(months, bool) or not isinstance(months, int) or months <= 0:
        raise ValueError("Invalid discount duration")

    discount_source = _evidence_source(
        document, f"line_items[{index}].discount_percent"
    )

    # A month duration alongside these full-term phrases needs review.
    if discount_source is not None and re.search(
        r"\b(?:full\s+term|todo\s+el\s+(?:plazo|per[ií]odo))\b",
        discount_source.quote,
        flags=re.IGNORECASE,
    ):
        return SourcedDate(value=None, status="unknown")

    start_sources = _supported_start_sources(document, start_date)
    duration_source = _evidence_source(
        document, f"line_items[{index}].discount_months"
    )

    if start_sources is None or duration_source is None:
        return SourcedDate(value=None, status="unknown")

    if not _duration_matches(
        duration_source.quote,
        months,
        discount_source,
        discount_percent,
    ):
        return SourcedDate(value=None, status="unknown")

    end_date = add_months(start_date, months) - timedelta(days=1)

    return SourcedDate(
        value=end_date,
        status="derived",
        sources=start_sources + (duration_source,),
    )