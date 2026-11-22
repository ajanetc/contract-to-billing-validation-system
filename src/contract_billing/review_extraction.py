"""Review a saved extraction response and its evidence."""

from contract_billing.check_evidence import check_document_evidence
from contract_billing.validate_extraction import validate_saved_extraction


def review_saved_extraction(result: dict, pages: list[dict]) -> dict:
    """Validate a saved response, then check its evidence quotes."""
    try:
        extracted = validate_saved_extraction(result)
    except (ValueError, KeyError, TypeError) as error:
        return {
            "validation_passed": False,
            "validation_error": f"{type(error).__name__}: {error}",
            "evidence_checks": [],
        }

    checks = check_document_evidence(extracted, pages)

    return {
        "validation_passed": True,
        "validation_error": None,
        "evidence_checks": checks,
    }