"""Validate a saved Claude extraction response."""

import json
import re
from decimal import Decimal

from contract_billing.schemas import ExtractedDocument

from contract_billing.resolve_dates import resolve_service_start

def validate_saved_extraction(result: dict) -> ExtractedDocument:
    """Read and validate an extraction from a saved API response."""
    response = result["response"]

    if response.get("stop_reason") != "end_turn":
        raise ValueError("The response did not finish normally.")

    content = response.get("content", [])

    if not content or any(block.get("type") != "text" for block in content):
        raise ValueError("Expected a response containing only text blocks.")

    text = "".join(block["text"] for block in content).strip()

    # Accept a single complete Markdown code fence around the JSON.
    fenced = re.fullmatch(
        r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```[ \t]*",
        text,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if fenced:
        text = fenced.group(1)

    # Preserve decimal precision when JSON contains numbers such as 456.00.
    data = json.loads(text, parse_float=Decimal)

    extracted = ExtractedDocument.model_validate(data)
    resolved = resolve_service_start(extracted)
    resolved.to_contract_document()

    return resolved