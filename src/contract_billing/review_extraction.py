"""Review a saved extraction response and its evidence."""

from contract_billing.check_evidence import check_document_evidence
from contract_billing.validate_extraction import parse_saved_extraction


def review_saved_extraction(result: dict, pages: list[dict]) -> dict:
    """Parse a saved response, check its quotes, and report strict conversion."""
    try:
        extracted = parse_saved_extraction(result)
    except (ValueError, KeyError, TypeError) as error:
        message = f"{type(error).__name__}: {error}"
        return {
            "parse_passed": False,
            "parse_error": message,
            "strict_conversion_passed": False,
            "strict_conversion_error": message,
            "validation_passed": False,
            "validation_error": message,
            "evidence_checks": [],
        }

    checks = check_document_evidence(extracted, pages)

    try:
        extracted.to_contract_document()
    except (ValueError, KeyError, TypeError) as error:
        message = f"{type(error).__name__}: {error}"
        return {
            "parse_passed": True,
            "parse_error": None,
            "strict_conversion_passed": False,
            "strict_conversion_error": message,
            "validation_passed": False,
            "validation_error": message,
            "evidence_checks": checks,
        }

    return {
        "parse_passed": True,
        "parse_error": None,
        "strict_conversion_passed": True,
        "strict_conversion_error": None,
        "validation_passed": True,
        "validation_error": None,
        "evidence_checks": checks,
    }