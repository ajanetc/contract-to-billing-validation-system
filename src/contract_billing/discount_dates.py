"""Conservative discount-end-date derivation from recorded evidence quotes.

Supports explicit English and Spanish calendar/numeric dates, relative service-start
offsets, numeric and word-form discount percentages, month durations, and full-term
clauses. Ambiguous, conflicting, or conditional wording remains ``unknown`` so
downstream validation routes it to review rather than guessing an end date.
"""

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal

from .dates import add_months
from .number_words import parse_number_word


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


ENGLISH_MONTHS = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}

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

_EN_MONTH_ALT = "|".join(ENGLISH_MONTHS)
_ISO_DATE_RE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_EN_MDY_TEXT_RE = re.compile(
    rf"\b({_EN_MONTH_ALT})\s+(\d{{1,2}}),\s*(\d{{4}})\b",
    flags=re.IGNORECASE,
)
_EN_DMY_TEXT_RE = re.compile(
    rf"(?<!\d)(\d{{1,2}})\s+({_EN_MONTH_ALT})\s+(\d{{4}})(?!\d)",
    flags=re.IGNORECASE,
)
_ES_DMY_TEXT_RE = re.compile(
    r"(?<!\d)(\d{1,2})\s+de\s+([a-záéíóúñ]+)\s+de\s+(\d{4})(?!\d)",
    flags=re.IGNORECASE,
)
_SLASH_DATE_RE = re.compile(r"(?<!\d)(\d{2})/(\d{2})/(\d{4})(?!\d)")

_CONDITIONAL_RE = re.compile(
    r"\b(?:if|unless|provided\s+that|subject\s+to|conditioned\s+on|"
    r"si|salvo|sujeto\s+a|condicionado\s+a)\b",
    flags=re.IGNORECASE,
)
_FULL_TERM_CONFLICT_RE = re.compile(
    r"\b(?:full\s+term|todo\s+el\s+(?:plazo|per[ií]odo))\b",
    flags=re.IGNORECASE,
)
_DURATION_CONFLICT_RE = re.compile(
    r"\b(?:for\s+the\s+first\s+(?:(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)\s+[a-z]+|[a-z0-9-]+)\s+months?|"
    r"durante\s+los\s+primeros\s+[a-záéíóú0-9-]+(?:\s+y\s+[a-záéíóú]+)?\s+meses)\b",
    flags=re.IGNORECASE,
)
_NUMERIC_PERCENT_RE = re.compile(r"(?<!\d)(\d+(?:[.,]\d+)?)\s*%")
_WORD_PERCENT_RE = re.compile(
    r"(?<![a-záéíóú-])((?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)\s+[a-z]+|[a-záéíóú0-9-]+(?:\s+y\s+[a-záéíóú]+)?)\s+(?:percent|por\s+ciento)\b",
    flags=re.IGNORECASE,
)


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


def _date_from_supported_quote(quote: str, language: str | None = None) -> date | None:
    """Extract a single unambiguous supported date from an evidence quote."""
    text = quote.strip()
    if not text or _CONDITIONAL_RE.search(text):
        return None

    found: set[date] = set()

    for match in _ISO_DATE_RE.finditer(text):
        try:
            found.add(
                date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
            )
        except ValueError:
            return None

    for match in _EN_MDY_TEXT_RE.finditer(text):
        month = ENGLISH_MONTHS[match.group(1).lower()]
        try:
            found.add(date(int(match.group(3)), month, int(match.group(2))))
        except ValueError:
            return None

    for match in _EN_DMY_TEXT_RE.finditer(text):
        month = ENGLISH_MONTHS[match.group(2).lower()]
        try:
            found.add(date(int(match.group(3)), month, int(match.group(1))))
        except ValueError:
            return None

    for match in _ES_DMY_TEXT_RE.finditer(text):
        month = SPANISH_MONTHS.get(match.group(2).lower())
        if month is None:
            return None
        try:
            found.add(date(int(match.group(3)), month, int(match.group(1))))
        except ValueError:
            return None

    for match in _SLASH_DATE_RE.finditer(text):
        first, second, year = (
            int(match.group(1)),
            int(match.group(2)),
            int(match.group(3)),
        )
        if language == "en":
            month, day = first, second
        elif language == "es":
            day, month = first, second
        else:
            # Without explicit document language, MM/DD vs. DD/MM is ambiguous.
            return None
        try:
            found.add(date(year, month, day))
        except ValueError:
            return None

    if len(found) != 1:
        return None

    return next(iter(found))


def _parse_supported_int_token(raw_token: str) -> int | None:
    return parse_number_word(raw_token)


def _relative_days_from_quote(quote: str) -> int | None:
    """Parse supported English or Spanish relative service-start wording."""
    text = " ".join(quote.strip().split())
    if _CONDITIONAL_RE.search(text):
        return None

    patterns = (
        r"(?:(?:service start date|the subscription term begins)\s+)?"
        r"([a-z0-9-]+(?:\s+[a-z0-9-]+)?)\s+days after the effective date\.?",
        r"(?:(?:fecha de inicio del servicio|el plazo de suscripci[oó]n comienza)\s+)?"
        r"([a-záéíóú0-9-]+(?:\s+y\s+[a-záéíóú]+|\s+[a-záéíóú0-9-]+)?)\s+"
        r"d[ií]as despu[eé]s de la fecha de entrada en vigor\.?",
    )

    for pattern in patterns:
        match = re.fullmatch(pattern, text, flags=re.IGNORECASE)
        if match is None:
            continue
        return _parse_supported_int_token(match.group(1))

    return None


def _percents_in_quote(quote: str) -> set[Decimal] | None:
    """Extract percentage values from a quote, returning None on unsupported tokens."""
    found: set[Decimal] = set()

    for match in _NUMERIC_PERCENT_RE.finditer(quote):
        found.add(Decimal(match.group(1).replace(",", ".")))

    for match in _WORD_PERCENT_RE.finditer(quote):
        parsed = _parse_supported_int_token(match.group(1))
        if parsed is None:
            return None
        found.add(Decimal(parsed))

    return found


def _quote_matches_percent(quote: str, expected_percent: Decimal) -> bool:
    percents = _percents_in_quote(quote)
    return percents is not None and percents == {expected_percent}


def _supported_start_sources(document, start_date):
    """Return sources for a supported start date, or None if unknown."""
    start_source = _evidence_source(document, "service_start_date")
    if start_source is None:
        return None

    language = document.get("fields", {}).get("language")

    # Direct calendar or language-disambiguated numeric service-start quote.
    if _relative_days_from_quote(start_source.quote) is None:
        quoted_start = _date_from_supported_quote(
            start_source.quote, language=language
        )
        if quoted_start == start_date:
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
        effective_source.quote, language=language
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

    disc_text = " ".join(discount_source.quote.strip().split())
    if _CONDITIONAL_RE.search(disc_text) or _DURATION_CONFLICT_RE.search(disc_text):
        return SourcedDate(value=None, status="unknown")

    if re.search(
        r"\b(?:for the full term|durante todo el plazo)\.?\s*$",
        disc_text,
        flags=re.IGNORECASE,
    ) is None:
        return SourcedDate(value=None, status="unknown")

    if not _quote_matches_percent(disc_text, discount_percent):
        return SourcedDate(value=None, status="unknown")

    try:
        term_end = date.fromisoformat(
            document["fields"]["term_end_date"]
        )
    except (KeyError, TypeError, ValueError):
        return SourcedDate(value=None, status="unknown")

    language = document.get("fields", {}).get("language")
    quoted_end = _date_from_supported_quote(
        end_source.quote, language=language
    )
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
    """Check supported English or Spanish duration wording and percentage agreement."""
    text = " ".join(quote.strip().split())
    if _CONDITIONAL_RE.search(text) or _FULL_TERM_CONFLICT_RE.search(text):
        return False

    duration_patterns = (
        r".*?\bfor the first\s+([a-z0-9-]+(?:\s+[a-z0-9-]+)?)\s+months?\.?",
        r".*?\bdurante los primeros\s+([a-záéíóú0-9-]+(?:\s+y\s+[a-záéíóú]+|\s+[a-záéíóú0-9-]+)?)\s+meses\.?",
    )
    parsed_months = None
    for pattern in duration_patterns:
        match = re.fullmatch(pattern, text, flags=re.IGNORECASE)
        if match is not None:
            parsed_months = _parse_supported_int_token(match.group(1))
            break

    if parsed_months != months:
        return False

    # If the duration quote also states a percentage, it must match discount_percent.
    inline_percents = _percents_in_quote(text)
    if inline_percents is None:
        return False
    if inline_percents and inline_percents != {discount_percent}:
        return False

    if discount_source is None:
        return False

    disc_text = " ".join(discount_source.quote.strip().split())
    if _CONDITIONAL_RE.search(disc_text):
        return False

    return _quote_matches_percent(disc_text, discount_percent)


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

    # A month duration alongside full-term phrases needs review.
    if discount_source is not None and _FULL_TERM_CONFLICT_RE.search(
        discount_source.quote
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