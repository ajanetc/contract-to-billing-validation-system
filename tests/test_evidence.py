from contract_billing.evidence import quote_is_on_page


PAGES = [
    {"page": 1, "text": "Order summary: 40 units."},
    {"page": 2, "text": "Pricing schedule:\n35 units at $62.50."},
]


def test_quote_on_correct_page():
    assert quote_is_on_page("35 units at $62.50.", 2, PAGES)


def test_quote_on_wrong_page():
    assert not quote_is_on_page("35 units at $62.50.", 1, PAGES)


def test_missing_quote():
    assert not quote_is_on_page("50 units", 2, PAGES)


def test_blank_quote():
    assert not quote_is_on_page(" ", 2, PAGES)


def test_whitespace_differences_are_allowed():
    assert quote_is_on_page("Pricing schedule: 35 units", 2, PAGES)