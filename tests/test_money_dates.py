from datetime import date
from decimal import Decimal

import pytest

from contract_billing.dates import add_months, term_end
from contract_billing.money import MoneyError, format_money, parse_amount, round_money, to_money


def test_to_money_rejects_float_bool_and_sub_cent():
    with pytest.raises(MoneyError):
        to_money(19.99)
    with pytest.raises(MoneyError):
        to_money(True)
    with pytest.raises(MoneyError):
        to_money("10.005")
    assert to_money("10.5") == Decimal("10.50")


def test_round_money_half_up():
    assert round_money(Decimal("2.675")) == Decimal("2.68")
    assert round_money(Decimal("-2.675")) == Decimal("-2.68")


def test_format_money_en_es():
    assert format_money(Decimal("1250.5"), "USD", "en") == "$1,250.50"
    assert format_money(Decimal("1250.5"), "EUR", "es") == "1.250,50 €"
    assert format_money(Decimal("-500"), "USD", "en") == "-$500.00"


def test_parse_amount_uses_document_language():
    assert parse_amount("1.250,50 €", "es") == Decimal("1250.50")
    assert parse_amount("$1,250.50", "en") == Decimal("1250.50")
    assert parse_amount("225,00 €", "es") == Decimal("225.00")
    with pytest.raises(MoneyError):
        parse_amount("1,250.50", "es")  # English format in a Spanish document: refuse to guess
    with pytest.raises(MoneyError):
        parse_amount("n/a", "en")


def test_add_months_clamps_to_month_end():
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert add_months(date(2028, 1, 31), 1) == date(2028, 2, 29)
    assert add_months(date(2026, 11, 15), 3) == date(2027, 2, 15)


def test_term_end():
    assert term_end(date(2026, 1, 15), 12) == date(2027, 1, 14)
    assert term_end(date(2026, 1, 1), 24) == date(2027, 12, 31)
