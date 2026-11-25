"""Money handling. Decimal only, never float; cents are exact."""
from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CENT = Decimal("0.01")


class MoneyError(ValueError):
    """Raised when an amount is missing, unreadable, or has sub-cent precision."""


def to_money(value: Decimal | int | str) -> Decimal:
    """Convert to an exact 2-decimal amount. Rejects floats, booleans, and sub-cent values."""
    if isinstance(value, (float, bool)):
        raise MoneyError("Floats and booleans are not accepted for money; pass str or Decimal.")
    try:
        d = Decimal(str(value))
    except InvalidOperation as exc:
        raise MoneyError(f"Unreadable amount: {value!r}") from exc
    if not d.is_finite():
        raise MoneyError(f"Non-finite amount: {value!r}")
    if d != d.quantize(CENT):
        raise MoneyError(f"Sub-cent precision not allowed: {value!r}")
    return d.quantize(CENT)


def round_money(value: Decimal) -> Decimal:
    """Round a calculated amount to cents (half up). Used only for computed totals."""
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def format_money(amount: Decimal, currency: str, language: str) -> str:
    """EN: $1,250.50 / €1,250.50   ES: 1.250,50 € / 1.250,50 US$"""
    amount = to_money(amount)
    sign = "-" if amount < 0 else ""
    whole, frac = f"{abs(amount):.2f}".split(".")
    groups = f"{int(whole):,}"
    if language == "es":
        groups = groups.replace(",", ".")
        symbol = "€" if currency == "EUR" else "US$"
        return f"{sign}{groups},{frac} {symbol}"
    symbol = "$" if currency == "USD" else "€"
    return f"{sign}{symbol}{groups}.{frac}"


_EN = re.compile(r"^-?\d{1,3}(,\d{3})*(\.\d{1,2})?$|^-?\d+(\.\d{1,2})?$")
_ES = re.compile(r"^-?\d{1,3}(\.\d{3})*(,\d{1,2})?$|^-?\d+(,\d{1,2})?$")


def parse_amount(text: str, language: str) -> Decimal:
    """Parse a displayed amount using the document language's number format.

    "1.250,50 €" (es) -> 1250.50 ; "$1,250.50" (en) -> 1250.50.
    Raises MoneyError instead of guessing when the text doesn't fit the format.
    """
    cleaned = re.sub(r"[^\d.,\-]", "", text or "")
    if not cleaned:
        raise MoneyError(f"No amount found in {text!r}")
    if language == "es":
        if not _ES.match(cleaned):
            raise MoneyError(f"Not a Spanish-format amount: {text!r}")
        cleaned = cleaned.replace(".", "").replace(",", ".")
    else:
        if not _EN.match(cleaned):
            raise MoneyError(f"Not an English-format amount: {text!r}")
        cleaned = cleaned.replace(",", "")
    return to_money(cleaned)
