"""Reconstruct effective-dated recurring term segments for a contract family.

Applies order forms, amendments, renewals, and terminations in chronological
order while tracking explicit, inherited, and unknown field provenance. PDF
quote verification, billing-frequency context checks, and one-time charge
comparisons are performed by companion modules in ``contract_billing.billing``.
"""

from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal

from .discount_dates import SourcedDate, derive_discount_end_date
from .money import to_money


@dataclass(frozen=True)
class SourcedValue:
    value: Decimal | int | None
    status: Literal["explicit", "inherited", "unknown"]
    source_document: str | None = None
    quote: str | None = None
    page: int | None = None


@dataclass(frozen=True)
class ReconstructedTerm:
    family_id: str
    sku: str
    start_date: date
    end_date: date
    quantity: SourcedValue
    unit_price: SourcedValue
    discount_percent: SourcedValue
    discount_end_date: SourcedDate


def _field_value(document, index, field):
    """Read a line value when the answer key records evidence for it."""
    path = f"line_items[{index}].{field}"
    matches = [
        entry for entry in document["evidence"]
        if entry["field"] == path
    ]

    if len(matches) > 1:
        raise ValueError(f"Multiple evidence entries for {path}")

    if not matches:
        return SourcedValue(value=None, status="unknown")

    item = document["fields"]["line_items"][index]
    raw = item[field]

    if raw is None or isinstance(raw, float):
        raise ValueError(f"Invalid value for {path}")

    if field == "quantity":
        if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
            raise ValueError(f"Invalid quantity for {path}")
        value = raw

    elif field == "unit_price":
        value = to_money(raw)
        if value <= 0:
            raise ValueError(f"Invalid price for {path}")

    else:
        value = Decimal(str(raw))
        if not value.is_finite() or not Decimal("0") <= value < Decimal("100"):
            raise ValueError(f"Invalid discount for {path}")

    source = matches[0]

    if not source.get("text") or not isinstance(source.get("page"), int):
        raise ValueError(f"Invalid evidence for {path}")

    if source["page"] < 1:
        raise ValueError(f"Invalid evidence page for {path}")

    return SourcedValue(
        value=value,
        status="explicit",
        source_document=document["doc_id"],
        quote=source["text"],
        page=source["page"],
    )


def _inherited(value):
    if value.status == "unknown":
        return value
    return replace(value, status="inherited")


def _new_term(document, index, family_id, start, end):
    item = document["fields"]["line_items"][index]
    quantity = _field_value(document, index, "quantity")
    price = _field_value(document, index, "unit_price")
    discount = _field_value(document, index, "discount_percent")

    if quantity.value is None or price.value is None:
        raise ValueError(f"Quantity or price lacks evidence for {item['sku']}")

    discount_end = derive_discount_end_date(
        document, index, start, discount.value
    )

    return ReconstructedTerm(
        family_id=family_id,
        sku=item["sku"],
        start_date=start,
        end_date=end,
        quantity=quantity,
        unit_price=price,
        discount_percent=discount,
        discount_end_date=discount_end,
    )


def reconstruct_family(documents):
    """Return recurring term segments for one synthetic contract family."""
    if not documents:
        raise ValueError("At least one document is required")

    families = {doc["family_id"] for doc in documents}
    if len(families) != 1:
        raise ValueError("Documents must belong to one family")

    ids = [doc["doc_id"] for doc in documents]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate document IDs")

    for doc in documents:
        if doc["fields"]["document_number"] != doc["doc_id"]:
            raise ValueError("Document ID does not match document number")

    orders = [
        doc for doc in documents
        if doc["fields"]["document_type"] == "order_form"
    ]
    if len(orders) != 1:
        raise ValueError("Exactly one order form is required")

    supported = {"order_form", "amendment", "renewal", "termination"}
    if any(doc["fields"]["document_type"] not in supported for doc in documents):
        raise ValueError("Unsupported document type")

    order = orders[0]
    order_fields = order["fields"]
    family_id = order["family_id"]
    window_start = date.fromisoformat(order_fields["service_start_date"])
    window_end = date.fromisoformat(order_fields["term_end_date"])

    if window_start > window_end:
        raise ValueError("Invalid order-form date range")

    current = {}
    completed = []

    for index, item in enumerate(order_fields["line_items"]):
        sku = item["sku"]

        if sku in current:
            raise ValueError(f"Duplicate SKU: {sku}")

        current[sku] = _new_term(
            order, index, family_id, window_start, window_end
        )

    if not current:
        raise ValueError("Order form has no product lines")

    events = []

    for doc in documents:
        fields = doc["fields"]
        doc_type = fields["document_type"]

        if doc_type == "order_form":
            continue

        if fields.get("references_document") != order["doc_id"]:
            raise ValueError("Document does not reference this order form")

        if fields["customer_name"] != order_fields["customer_name"]:
            raise ValueError("Customer mismatch")

        if fields["currency"] != order_fields["currency"]:
            raise ValueError("Currency mismatch")

        if doc_type == "amendment":
            date_evidence = [
                entry for entry in doc["evidence"]
                if entry["field"] == "effective_date"
            ]

            if len(date_evidence) != 1:
                raise ValueError("Amendment effective date needs evidence")

            source = date_evidence[0]

            if (
                not source.get("text")
                or not isinstance(source.get("page"), int)
                or source["page"] < 1
            ):
                raise ValueError("Invalid amendment effective date evidence")

            event_date = date.fromisoformat(fields["effective_date"])

        elif doc_type == "renewal":
            event_date = date.fromisoformat(fields["service_start_date"])

        else:
            event_date = date.fromisoformat(fields["termination_date"])

        events.append((event_date, doc))

    events.sort(key=lambda event: event[0])

    event_dates = [event_date for event_date, _ in events]
    if len(event_dates) != len(set(event_dates)):
        raise ValueError("Multiple changes on the same date need review")

    terminated = False

    for event_date, document in events:
        fields = document["fields"]
        doc_type = fields["document_type"]

        if terminated:
            raise ValueError("A document takes effect after termination")

        if doc_type == "amendment":
            seen_skus = set()

            for index, item in enumerate(fields["line_items"]):
                sku = item["sku"]

                if sku in seen_skus:
                    raise ValueError(f"Duplicate amendment SKU: {sku}")
                seen_skus.add(sku)

                if sku not in current:
                    if not window_start <= event_date <= window_end:
                        raise ValueError(
                            f"Added product date is outside the term: {sku}"
                        )

                    duration_field = f"line_items[{index}].discount_months"
                    if item.get("discount_months") is not None or any(
                        entry["field"] == duration_field
                        for entry in document["evidence"]
                    ):
                        raise ValueError(
                            "Added-product discount duration is not supported"
                        )

                    current[sku] = _new_term(
                        document, index, family_id, event_date, window_end
                    )
                    continue

                previous = current[sku]

                if not previous.start_date < event_date <= previous.end_date:
                    raise ValueError(f"Unsupported amendment date for {sku}")

                discount_fields = {
                    f"line_items[{index}].discount_percent",
                    f"line_items[{index}].discount_months",
                }

                if any(
                    entry["field"] in discount_fields
                    for entry in document["evidence"]
                ):
                    raise ValueError(
                        "Amendment discount changes are not supported"
                    )

                if item.get("discount_months") is not None:
                    raise ValueError(
                        "Amendment discount duration is not supported"
                    )

                raw_discount = item.get("discount_percent")

                if isinstance(raw_discount, float):
                    raise ValueError("Float discount is not supported")

                if raw_discount is not None and Decimal(str(raw_discount)) != 0:
                    raise ValueError(
                        "Amendment discount changes are not supported"
                    )

                quantity = _field_value(document, index, "quantity")
                price = _field_value(document, index, "unit_price")

                if quantity.value is None or price.value is None:
                    raise ValueError(
                        f"Amendment quantity or price lacks evidence: {sku}"
                    )

                completed.append(
                    replace(previous, end_date=event_date - timedelta(days=1))
                )
                current[sku] = replace(
                    previous,
                    start_date=event_date,
                    quantity=quantity,
                    unit_price=price,
                    discount_percent=_inherited(previous.discount_percent),
                )

        elif doc_type == "renewal":
            if event_date != window_end + timedelta(days=1):
                raise ValueError("Renewal is not contiguous with the prior term")

            renewal_end = date.fromisoformat(fields["term_end_date"])

            if renewal_end < event_date:
                raise ValueError("Invalid renewal date range")

            completed.extend(current.values())
            current = {}

            for index, item in enumerate(fields["line_items"]):
                sku = item["sku"]

                if sku in current:
                    raise ValueError(f"Duplicate renewal SKU: {sku}")

                current[sku] = _new_term(
                    document, index, family_id, event_date, renewal_end
                )

            if not current:
                raise ValueError("Renewal has no product lines")

            window_start = event_date
            window_end = renewal_end

        elif doc_type == "termination":
            notice_date = date.fromisoformat(fields["effective_date"])

            if notice_date > event_date:
                raise ValueError("Termination date is before the notice date")

            if not window_start <= event_date <= window_end:
                raise ValueError("Termination date is outside the current term")

            for term in current.values():
                if term.start_date > event_date:
                    raise ValueError("Termination precedes a term segment")

                completed.append(replace(term, end_date=event_date))

            current = {}
            terminated = True

    return sorted(
        completed + list(current.values()),
        key=lambda term: (term.sku, term.start_date),
    )