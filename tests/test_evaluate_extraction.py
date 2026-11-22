from contract_billing.evaluate_extraction import score_header_fields
from contract_billing.schemas import ExtractedDocument


def evidence(value):
    return {"value": value, "quote": "example quote", "page": 1}


def example_document():
    return ExtractedDocument.model_validate(
        {
            "document_type": evidence("termination"),
            "language": "en",
            "customer_name": evidence("Example Co"),
            "document_number": evidence("TRM-001"),
            "references_document": evidence("OF-001"),
            "effective_date": evidence("2026-01-01"),
            "currency": evidence("USD"),
            "termination_date": evidence("2026-02-01"),
        }
    )


def example_answer():
    return {
        "document_type": "termination",
        "language": "en",
        "customer_name": "Example Co",
        "document_number": "TRM-001",
        "references_document": "OF-001",
        "effective_date": "2026-01-01",
        "service_start_date": None,
        "term_end_date": None,
        "billing_frequency": None,
        "currency": "USD",
        "termination_date": "2026-02-01",
    }


def by_field(scores):
    return {score["field"]: score for score in scores}


def test_correct_field():
    scores = score_header_fields(example_document(), example_answer())
    assert by_field(scores)["customer_name"]["status"] == "correct"


def test_incorrect_field():
    answer = example_answer()
    answer["customer_name"] = "Different Co"

    scores = score_header_fields(example_document(), answer)

    assert by_field(scores)["customer_name"]["status"] == "incorrect"


def test_missing_expected_field():
    document = example_document().model_copy(
        update={"termination_date": None}
    )

    scores = score_header_fields(document, example_answer())

    assert by_field(scores)["termination_date"]["status"] == "missing"


def test_not_applicable_field():
    scores = score_header_fields(example_document(), example_answer())
    assert by_field(scores)["service_start_date"]["status"] == "not_applicable"