"""Assign an evidenced or inherited billing frequency to a reconstructed term.

Requires the complete document family. Carries an order form's explicit billing
frequency forward across amendments that leave ``billing_frequency`` unstated,
while routing segments affected by unverified or conflicting amendment
frequencies to ``unknown`` for manual review.
"""

from dataclasses import replace
from datetime import date

from .term_context import SourcedText, extract_billing_context


def _unknown(reason):
    return SourcedText(
        value=None,
        status="unknown",
        reason=reason,
    )


def _recorded_date(document, field):
    """Read an ISO date with one structurally valid evidence entry."""
    fields = document.get("fields")
    evidence = document.get("evidence")

    if not isinstance(fields, dict) or not isinstance(evidence, list):
        return None

    if any(not isinstance(entry, dict) for entry in evidence):
        return None

    matches = [
        entry for entry in evidence
        if entry.get("field") == field
    ]

    if len(matches) != 1:
        return None

    quote = matches[0].get("text")
    page = matches[0].get("page")

    if (
        not isinstance(quote, str)
        or not quote.strip()
        or isinstance(page, bool)
        or not isinstance(page, int)
        or page < 1
    ):
        return None

    raw = fields.get(field)
    if not isinstance(raw, str):
        return None

    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def frequency_for_term(term, documents):
    """Return an explicit frequency or an unknown value for one term."""
    if not documents or any(not isinstance(doc, dict) for doc in documents):
        return _unknown("A complete document family is required")

    if any(doc.get("family_id") != term.family_id for doc in documents):
        return _unknown("Documents do not all belong to the term's family")

    if type(term.start_date) is not date or type(term.end_date) is not date:
        return _unknown("Invalid term dates")

    if term.start_date > term.end_date:
        return _unknown("Invalid term date range")

    ids = [doc.get("doc_id") for doc in documents]
    if any(not isinstance(doc_id, str) or not doc_id for doc_id in ids):
        return _unknown("A document ID is missing")

    if len(ids) != len(set(ids)):
        return _unknown("Duplicate document IDs")

    if any(not isinstance(doc.get("fields"), dict) for doc in documents):
        return _unknown("Invalid document fields")

    supported_types = {"order_form", "amendment", "renewal", "termination"}

    if any(
        doc["fields"].get("document_type") not in supported_types
        for doc in documents
    ):
        return _unknown("Unsupported document type")

    orders = [
        doc for doc in documents
        if doc["fields"]["document_type"] == "order_form"
    ]

    if len(orders) != 1:
        return _unknown("Exactly one order form is required")

    order = orders[0]

    if any(
        doc["fields"].get("references_document") != order["doc_id"]
        for doc in documents
        if doc is not order
    ):
        return _unknown("A document does not reference the order form")

    windows = []

    for doc in documents:
        doc_type = doc["fields"]["document_type"]

        if doc_type not in {"order_form", "renewal"}:
            continue

        start = _recorded_date(doc, "service_start_date")
        end = _recorded_date(doc, "term_end_date")

        if start is None or end is None or start > end:
            return _unknown("A term window has missing or invalid dates")

        windows.append((start, end, doc))

    windows.sort(key=lambda window: window[0])

    for previous, current in zip(windows, windows[1:]):
        if current[0] <= previous[1]:
            return _unknown("Order or renewal windows overlap")

    matching_windows = [
        (start, end, doc)
        for start, end, doc in windows
        if start <= term.start_date and term.end_date <= end
    ]

    if len(matching_windows) != 1:
        return _unknown("Term does not fit exactly one recorded window")

    window_start, _, source_document = matching_windows[0]
    window_type = source_document["fields"]["document_type"]

    try:
        window_context = extract_billing_context(source_document)
    except ValueError as error:
        return _unknown(f"Billing context needs review: {error}")

    if window_context.billing_frequency.status != "explicit":
        return window_context.billing_frequency

    inherited_across_amendment = False

    for doc in documents:
        doc_type = doc["fields"]["document_type"]

        if doc_type == "amendment":
            effective_date = _recorded_date(doc, "effective_date")

            if effective_date is None:
                return _unknown("Amendment effective date needs review")

            # An order may be affected by an amendment before it starts.
            # A renewal's explicit frequency starts a new window.
            relevant_to_window = (
                window_type == "order_form"
                or effective_date >= window_start
            )

            if relevant_to_window and effective_date <= term.end_date:
                has_freq_field = doc["fields"].get("billing_frequency") is not None
                has_freq_evidence = any(
                    isinstance(entry, dict)
                    and entry.get("field") == "billing_frequency"
                    for entry in doc.get("evidence", [])
                )
                if has_freq_field or has_freq_evidence:
                    try:
                        amd_context = extract_billing_context(doc)
                    except ValueError as error:
                        return _unknown(f"Amendment billing context needs review: {error}")

                    if (
                        amd_context.billing_frequency.status != "explicit"
                        or amd_context.billing_frequency.value
                        != window_context.billing_frequency.value
                    ):
                        return _unknown(
                            "Amendment contains unverified or conflicting billing_frequency"
                        )

                inherited_across_amendment = True

        elif doc_type == "termination":
            termination_date = _recorded_date(doc, "termination_date")

            if termination_date is None:
                return _unknown("Termination date needs review")

            if term.end_date > termination_date:
                return _unknown("Term extends beyond termination")

    if inherited_across_amendment:
        return replace(window_context.billing_frequency, status="inherited")

    return window_context.billing_frequency