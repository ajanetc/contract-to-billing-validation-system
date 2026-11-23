"""Read and validate saved Claude extraction responses."""

import json
import re
from decimal import Decimal

from contract_billing.resolve_dates import resolve_service_start
from contract_billing.schemas import ExtractedDocument


def parse_saved_extraction(result: dict) -> ExtractedDocument:
    """Parse and validate the extraction schema without approving billing."""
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

    # Preserve decimal precision for JSON numbers.
    data = json.loads(text, parse_float=Decimal)

    extracted = ExtractedDocument.model_validate(data)
    return resolve_service_start(extracted)


def validate_saved_extraction(result: dict) -> ExtractedDocument:
    """Parse an extraction and enforce the existing conversion safeguards."""
    extracted = parse_saved_extraction(result)
    extracted.to_contract_document()
    return extracted