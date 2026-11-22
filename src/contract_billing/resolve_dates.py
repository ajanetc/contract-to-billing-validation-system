"""Resolve supported relative dates using Python."""

from datetime import date, timedelta

from contract_billing.schemas import Evidenced, ExtractedDocument


def resolve_service_start(extracted: ExtractedDocument) -> ExtractedDocument:
    """Resolve days after the effective date, if an offset was extracted."""
    offset = extracted.relative_service_start_days

    if offset is None:
        return extracted

    if extracted.service_start_date is not None:
        raise ValueError(
            "Both a direct and a relative service start were supplied."
        )

    if offset.value < 0:
        raise ValueError("Relative service-start days cannot be negative.")

    resolved_date = extracted.effective_date.value + timedelta(days=offset.value)

    # This quote supports the relative clause, not a literal printed date.
    derived_start = Evidenced[date](
        value=resolved_date,
        quote=offset.quote,
        page=offset.page,
    )

    return extracted.model_copy(
        update={"service_start_date": derived_start}
    )