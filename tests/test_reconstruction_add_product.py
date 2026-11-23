import json
from datetime import date
from decimal import Decimal
from pathlib import Path

from contract_billing.reconstruction import reconstruct_family


def test_amendment_can_add_a_product_without_assuming_a_discount():
    path = Path(__file__).resolve().parents[1] / "data" / "answer_key.json"

    with path.open(encoding="utf-8") as file:
        answer_key = json.load(file)

    family = [
        doc for doc in answer_key["documents"]
        if doc["family_id"] == "F005"
    ]
    order = next(
        doc for doc in family
        if doc["fields"]["document_type"] == "order_form"
    )
    amendment = next(
        doc for doc in family
        if doc["fields"]["document_type"] == "amendment"
        and any(
            item["sku"] == "SSO-ADD"
            for item in doc["fields"]["line_items"]
        )
    )

    assert all(
        item["sku"] != "SSO-ADD"
        for item in order["fields"]["line_items"]
    )

    items = amendment["fields"]["line_items"]
    index = next(
        i for i, item in enumerate(items)
        if item["sku"] == "SSO-ADD"
    )

    # Make the unsupported-zero case explicit in this in-memory test.
    items[index]["discount_percent"] = "0"
    discount_field = f"line_items[{index}].discount_percent"
    amendment["evidence"] = [
        entry for entry in amendment["evidence"]
        if entry["field"] != discount_field
    ]

    terms = reconstruct_family([order, amendment])
    added = next(term for term in terms if term.sku == "SSO-ADD")

    assert added.start_date == date.fromisoformat(
        amendment["fields"]["effective_date"]
    )
    assert added.end_date == date.fromisoformat(
        order["fields"]["term_end_date"]
    )
    assert added.quantity.value == items[index]["quantity"]
    assert added.unit_price.value == Decimal(items[index]["unit_price"])
    assert added.unit_price.source_document == amendment["doc_id"]
    assert added.discount_percent.status == "unknown"
    assert added.discount_percent.value is None