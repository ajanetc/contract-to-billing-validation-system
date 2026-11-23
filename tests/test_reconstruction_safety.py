import json
from pathlib import Path

import pytest

from contract_billing.reconstruction import reconstruct_family


def get_document(document_id):
    path = Path(__file__).resolve().parents[1] / "data" / "answer_key.json"

    with path.open(encoding="utf-8") as file:
        answer_key = json.load(file)

    return next(
        doc for doc in answer_key["documents"]
        if doc["doc_id"] == document_id
    )


def test_amendment_date_without_evidence_is_rejected():
    order = get_document("OF-2025-0002")
    amendment = get_document("AMD-0002-01")

    amendment["evidence"] = [
        entry for entry in amendment["evidence"]
        if entry["field"] != "effective_date"
    ]

    with pytest.raises(ValueError, match="evidence"):
        reconstruct_family([order, amendment])


def test_amendment_discount_duration_is_not_silently_ignored():
    order = get_document("OF-2025-0002")
    amendment = get_document("AMD-0002-01")

    amendment["fields"]["line_items"][0]["discount_months"] = 3

    with pytest.raises(ValueError, match="discount"):
        reconstruct_family([order, amendment])