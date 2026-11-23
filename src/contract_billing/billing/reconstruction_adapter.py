"""Convert reconstructed terms into billing-comparison rows.

The original reconstructed terms retain their evidence. These rows contain
values only and are not independently verified against the PDFs.
"""

from datetime import date

from ..reconstruction import ReconstructedTerm


def _sourced_value(sourced, field):
    if sourced.status == "unknown":
        if sourced.value is not None:
            raise ValueError(f"Unknown {field} must not have a value")
        return None

    if sourced.status not in {"explicit", "inherited"}:
        raise ValueError(f"Unsupported status for {field}")

    if sourced.value is None:
        raise ValueError(f"Known {field} must have a value")

    return sourced.value


def _discount_end_date(sourced):
    if sourced.status in {"unknown", "not_applicable"}:
        if sourced.value is not None:
            raise ValueError(
                "Unknown or not-applicable discount end date "
                "must not have a value"
            )
        return None

    if sourced.status != "derived" or type(sourced.value) is not date:
        raise ValueError("Invalid derived discount end date")

    return sourced.value.isoformat()


def reconstructed_terms_to_rows(
    terms: list[ReconstructedTerm],
) -> list[dict]:
    """Make comparison rows without inventing missing contract values."""
    rows = []

    for term in terms:
        if type(term.start_date) is not date or type(term.end_date) is not date:
            raise ValueError("Term dates must be dates")

        if term.start_date > term.end_date:
            raise ValueError("Term start date must not be after end date")

        rows.append(
            {
                "family_id": term.family_id,
                "sku": term.sku,
                "start_date": term.start_date.isoformat(),
                "end_date": term.end_date.isoformat(),
                "quantity": _sourced_value(term.quantity, "quantity"),
                "unit_price": _sourced_value(term.unit_price, "unit_price"),
                "discount_percent": _sourced_value(
                    term.discount_percent,
                    "discount_percent",
                ),
                "discount_end_date": _discount_end_date(
                    term.discount_end_date
                ),
            }
        )

    return rows