"""Shared test fixtures and builders."""

import copy
import functools
import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ANSWER_KEY_PATH = PROJECT_ROOT / "data" / "answer_key.json"


@functools.lru_cache(maxsize=1)
def _raw_answer_key_documents() -> list[dict]:
    with ANSWER_KEY_PATH.open(encoding="utf-8") as file:
        return json.load(file)["documents"]


def answer_key_document(doc_id: str) -> dict:
    """Return a fresh copy of one document from data/answer_key.json."""
    for doc in _raw_answer_key_documents():
        if doc["doc_id"] == doc_id:
            return copy.deepcopy(doc)
    raise KeyError(f"Document not found in answer_key.json: {doc_id}")


def answer_key_family(family_id: str) -> list[dict]:
    """Return fresh copies of all documents for one family from answer_key.json."""
    docs = [
        copy.deepcopy(doc)
        for doc in _raw_answer_key_documents()
        if doc["family_id"] == family_id
    ]
    if not docs:
        raise KeyError(f"Family not found in answer_key.json: {family_id}")
    return docs


def ev(value, quote="example", page=1) -> dict:
    """Build an Evidenced JSON payload dictionary."""
    return {"value": value, "quote": quote, "page": page}


def billing_row(**overrides) -> dict:
    """Build a billing setup/expected comparison row dictionary."""
    row = {
        "family_id": "F001",
        "sku": "SKU-1",
        "quantity": 5,
        "unit_price": "100.00",
        "start_date": "2025-01-01",
        "end_date": "2025-12-31",
    }
    row.update(overrides)
    return row
