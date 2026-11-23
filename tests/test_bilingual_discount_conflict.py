import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from contract_billing.discount_dates import derive_discount_end_date


def get_renewal():
    path = Path(__file__).resolve().parents[1] / "data" / "answer_key.json"

    with path.open(encoding="utf-8") as file:
        answer_key = json.load(file)

    return next(
        doc for doc in answer_key["documents"]
        if doc["doc_id"] == "RNW-0023-01"
    )


@pytest.mark.parametrize(
    "full_term_quote",
    [
        "20 % durante todo el plazo",
        "20 % por todo el período",
        "20% for the full term",
    ],
)
def test_conflicting_full_term_and_english_duration_stays_unknown(
    full_term_quote,
):
    renewal = get_renewal()

    # Invent conflicting evidence in memory; this is not a claim about
    # the actual renewal PDF.
    for entry in renewal["evidence"]:
        if entry["field"] == "line_items[0].discount_percent":
            entry["text"] = full_term_quote
        elif entry["field"] == "line_items[0].discount_months":
            entry["text"] = "for the first 3 months"

    end = derive_discount_end_date(
        renewal,
        index=0,
        start_date=date(2026, 8, 15),
        discount_percent=Decimal("20"),
    )

    assert end.status == "unknown"
    assert end.value is None


def test_spanish_percentage_disagreement_stays_unknown():
    renewal = get_renewal()

    for entry in renewal["evidence"]:
        if entry["field"] == "line_items[0].discount_percent":
            entry["text"] = "21 %"

    end = derive_discount_end_date(
        renewal,
        index=0,
        start_date=date(2026, 8, 15),
        discount_percent=Decimal("20"),
    )

    assert end.status == "unknown"
    assert end.value is None