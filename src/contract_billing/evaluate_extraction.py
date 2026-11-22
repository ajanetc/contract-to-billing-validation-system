"""Compare extracted document-level values with the answer key."""

from contract_billing.schemas import ExtractedDocument


HEADER_FIELDS = (
    "document_type",
    "language",
    "customer_name",
    "document_number",
    "references_document",
    "effective_date",
    "service_start_date",
    "term_end_date",
    "billing_frequency",
    "currency",
    "termination_date",
)


def score_header_fields(extracted: ExtractedDocument, answer: dict) -> list[dict]:
    """Score document-level fields without filling in missing values."""
    data = extracted.model_dump(mode="json")
    scores = []

    for field in HEADER_FIELDS:
        raw_prediction = data[field]

        # Most fields are wrapped in evidence; language is not.
        if isinstance(raw_prediction, dict):
            predicted = raw_prediction["value"]
        else:
            predicted = raw_prediction

        expected = answer[field]

        if expected is None and predicted is None:
            status = "not_applicable"
        elif predicted is None:
            status = "missing"
        elif predicted == expected:
            status = "correct"
        else:
            status = "incorrect"

        source = "extracted" if predicted is not None else "not_extracted"

        if (
            field == "service_start_date"
            and extracted.relative_service_start_days is not None
            and predicted is not None
        ):
            source = "derived"

        scores.append(
            {
                "field": field,
                "predicted": predicted,
                "expected": expected,
                "status": status,
                "source": source,
            }
        )

    return scores