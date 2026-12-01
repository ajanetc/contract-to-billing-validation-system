"""Parse English and Spanish number words (1-99) and integer digit strings."""

from __future__ import annotations

_EN_ONES: dict[str, int] = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
}

_EN_TEENS: dict[str, int] = {
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
}

_EN_TENS: dict[str, int] = {
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}

_ES_DIRECT: dict[str, int] = {
    "uno": 1,
    "un": 1,
    "una": 1,
    "dos": 2,
    "tres": 3,
    "cuatro": 4,
    "cinco": 5,
    "seis": 6,
    "siete": 7,
    "ocho": 8,
    "nueve": 9,
    "diez": 10,
    "once": 11,
    "doce": 12,
    "trece": 13,
    "catorce": 14,
    "quince": 15,
    "dieciséis": 16,
    "dieciseis": 16,
    "diecisiete": 17,
    "dieciocho": 18,
    "diecinueve": 19,
    "veinte": 20,
    "veintiuno": 21,
    "veintiún": 21,
    "veintiun": 21,
    "veintiuna": 21,
    "veintidós": 22,
    "veintidos": 22,
    "veintitrés": 23,
    "veintitres": 23,
    "veinticuatro": 24,
    "veinticinco": 25,
    "veintiséis": 26,
    "veintiseis": 26,
    "veintisiete": 27,
    "veintiocho": 28,
    "veintinueve": 29,
}

_ES_TENS: dict[str, int] = {
    "treinta": 30,
    "cuarenta": 40,
    "cincuenta": 50,
    "sesenta": 60,
    "setenta": 70,
    "ochenta": 80,
    "noventa": 90,
}

_ES_COMPOUND_ONES: dict[str, int] = {
    "uno": 1,
    "un": 1,
    "una": 1,
    "dos": 2,
    "tres": 3,
    "cuatro": 4,
    "cinco": 5,
    "seis": 6,
    "siete": 7,
    "ocho": 8,
    "nueve": 9,
}


def _build_word_lookup() -> dict[str, int]:
    table: dict[str, int] = {}
    table.update(_EN_ONES)
    table.update(_EN_TEENS)
    table.update(_EN_TENS)
    for tens_word, tens_val in _EN_TENS.items():
        for ones_word, ones_val in _EN_ONES.items():
            val = tens_val + ones_val
            table[f"{tens_word}-{ones_word}"] = val
            table[f"{tens_word} {ones_word}"] = val

    table.update(_ES_DIRECT)
    table.update(_ES_TENS)
    for tens_word, tens_val in _ES_TENS.items():
        for ones_word, ones_val in _ES_COMPOUND_ONES.items():
            table[f"{tens_word} y {ones_word}"] = tens_val + ones_val

    return table


WORD_NUMBERS: dict[str, int] = _build_word_lookup()


def parse_number_word(token: str) -> int | None:
    """Parse an integer digit string or EN/ES number word (1-99)."""
    if not isinstance(token, str):
        return None
    cleaned = " ".join(token.strip().lower().split())
    if not cleaned:
        return None
    if cleaned.isascii() and cleaned.isdigit():
        return int(cleaned)
    return WORD_NUMBERS.get(cleaned)
