"""Check evidence throughout an extracted document."""

from pydantic import BaseModel

from contract_billing.evidence import quote_is_on_page
from contract_billing.schemas import Evidenced, ExtractedDocument


def check_document_evidence(
    extracted: ExtractedDocument,
    pages: list[dict],
) -> list[dict]:
    """Report whether each evidence quote appears on its stated page."""
    checks = []

    def visit(value, path: str):
        # A derived start date reuses the offset quote. Check the offset
        # itself instead of counting that quote twice.
        if (
            path == "service_start_date"
            and extracted.relative_service_start_days is not None
        ):
            return

        if isinstance(value, Evidenced):
            checks.append(
                {
                    "field": path,
                    "page": value.page,
                    "quote": value.quote,
                    "quote_found": quote_is_on_page(
                        value.quote, value.page, pages
                    ),
                }
            )
        elif isinstance(value, BaseModel):
            for field_name in type(value).model_fields:
                child_path = f"{path}.{field_name}" if path else field_name
                visit(getattr(value, field_name), child_path)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                visit(item, f"{path}[{index}]")

    visit(extracted, "")
    return checks