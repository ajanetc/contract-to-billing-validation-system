"""Convert parsed extractions into reconstruction records.

This preserves recorded quotes but does not check them against the PDF or
establish that they semantically support the extracted values.
"""

from contract_billing.schemas import ExtractedDocument


def _flatten_evidence(value, path, evidence):
    if isinstance(value, dict):
        if set(value) == {"value", "quote", "page"}:
            evidence.append(
                {
                    "field": path,
                    "text": value["quote"],
                    "page": value["page"],
                }
            )
            return value["value"]

        return {
            key: _flatten_evidence(
                child,
                f"{path}.{key}" if path else key,
                evidence,
            )
            for key, child in value.items()
        }

    if isinstance(value, list):
        return [
            _flatten_evidence(child, f"{path}[{index}]", evidence)
            for index, child in enumerate(value)
        ]

    return value


def extraction_to_record(
    extracted: ExtractedDocument,
    document_id: str,
    family_id: str,
) -> dict:
    """Build a reconstruction record without inventing missing values."""
    if not isinstance(extracted, ExtractedDocument):
        raise ValueError("Expected a parsed ExtractedDocument")

    if not isinstance(document_id, str) or not document_id.strip():
        raise ValueError("Document ID is required")

    if not isinstance(family_id, str) or not family_id.strip():
        raise ValueError("Family ID is required")

    if extracted.document_number.value != document_id:
        raise ValueError("Extracted document number does not match document ID")

    # A derived start needs special provenance handling that this bridge
    # does not yet implement.
    if extracted.relative_service_start_days is not None:
        raise ValueError("Relative service starts are not supported yet")

    evidence = []
    fields = _flatten_evidence(
        extracted.model_dump(mode="json"),
        "",
        evidence,
    )

    return {
        "doc_id": document_id,
        "family_id": family_id,
        "fields": fields,
        "evidence": evidence,
    }