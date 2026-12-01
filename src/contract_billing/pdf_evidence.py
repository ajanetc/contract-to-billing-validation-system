"""Supporting contract evidence extraction and in-memory PDF page highlighting.

Maps each billing control exception back to its exact extracted/reconstructed
provenance citations (document, field, verbatim quote, page, and verification
state) and renders highlighted PNG previews without modifying source PDFs.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

import pymupdf

from .billing.comparison import ComparisonResult
from .billing.one_time_comparison import OneTimeFinding
from .billing.schedule_adapter import ScheduleFinding
from .billing.term_frequency import frequency_for_term
from .reconstruction import ReconstructedTerm
from .schemas import DocumentType, ExtractedDocument


@dataclass(frozen=True)
class EvidenceCitation:
    document_id: str
    field: str
    quote: str
    page: int
    status: str = "explicit"
    quote_found_on_page: bool = True

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict) -> "EvidenceCitation":
        return cls(
            document_id=str(raw["document_id"]),
            field=str(raw["field"]),
            quote=str(raw["quote"]),
            page=int(raw["page"]),
            status=str(raw.get("status", "explicit")),
            quote_found_on_page=bool(raw.get("quote_found_on_page", True)),
        )


def _overlaps(a_start: date, a_end: date, b_start: date, b_end: date) -> bool:
    return a_start <= b_end and b_start <= a_end


def _quote_verified(
    evidence_checks: dict[str, list[dict]],
    doc_id: str | None,
    quote: str | None,
    page: int | None,
) -> bool:
    if not doc_id or not quote or page is None:
        return False
    checks = evidence_checks.get(doc_id, [])
    if not checks:
        return True
    for entry in checks:
        if entry.get("page") == page and entry.get("quote") == quote:
            return bool(entry.get("quote_found"))
    return True


def _dedupe_citations(items: list[EvidenceCitation]) -> tuple[EvidenceCitation, ...]:
    seen: set[tuple[str, str, str, int]] = set()
    out: list[EvidenceCitation] = []
    for item in items:
        key = (item.document_id, item.field, item.quote, item.page)
        if key not in seen:
            seen.add(key)
            out.append(item)
    return tuple(out)


def _add_evidenced_header(
    bucket: list[EvidenceCitation],
    doc_id: str,
    extracted: ExtractedDocument,
    attr: str,
    evidence_checks: dict[str, list[dict]],
    status: str = "explicit",
) -> None:
    ev = getattr(extracted, attr, None)
    if ev is None:
        return
    bucket.append(
        EvidenceCitation(
            document_id=doc_id,
            field=attr,
            quote=ev.quote,
            page=ev.page,
            status=status,
            quote_found_on_page=_quote_verified(
                evidence_checks, doc_id, ev.quote, ev.page
            ),
        )
    )


def citations_for_recurring_finding(
    finding: ComparisonResult,
    terms: Sequence[ReconstructedTerm],
    extractions_by_doc: dict[str, ExtractedDocument],
    records: list[dict],
    evidence_checks: dict[str, list[dict]],
) -> tuple[EvidenceCitation, ...]:
    """Build ordered contract citations supporting one recurring setup finding."""
    citations: list[EvidenceCitation] = []
    matching_terms = [
        t
        for t in terms
        if t.sku == finding.sku
        and _overlaps(t.start_date, t.end_date, finding.start_date, finding.end_date)
    ]

    if finding.field == "coverage":
        # Attach all family window/lifecycle dates so start, amendment, and termination
        # cut-offs (including notice date vs. termination date) are visible together.
        for doc_id, ext in extractions_by_doc.items():
            dtype = ext.document_type.value
            if dtype in (DocumentType.ORDER_FORM, DocumentType.RENEWAL):
                if ext.relative_service_start_days is not None:
                    _add_evidenced_header(
                        citations, doc_id, ext, "effective_date", evidence_checks
                    )
                    _add_evidenced_header(
                        citations,
                        doc_id,
                        ext,
                        "relative_service_start_days",
                        evidence_checks,
                        status="derived",
                    )
                else:
                    _add_evidenced_header(
                        citations, doc_id, ext, "service_start_date", evidence_checks
                    )
                _add_evidenced_header(
                    citations, doc_id, ext, "term_end_date", evidence_checks
                )
            elif dtype == DocumentType.AMENDMENT:
                _add_evidenced_header(
                    citations, doc_id, ext, "effective_date", evidence_checks
                )
            elif dtype == DocumentType.TERMINATION:
                _add_evidenced_header(
                    citations, doc_id, ext, "termination_date", evidence_checks
                )
                _add_evidenced_header(
                    citations, doc_id, ext, "effective_date", evidence_checks
                )

    for term in matching_terms:
        if finding.field in ("quantity", "coverage") and term.quantity.quote:
            doc_id = term.quantity.source_document or ""
            citations.append(
                EvidenceCitation(
                    document_id=doc_id,
                    field=f"{term.sku}.quantity",
                    quote=term.quantity.quote,
                    page=term.quantity.page or 1,
                    status=term.quantity.status,
                    quote_found_on_page=_quote_verified(
                        evidence_checks,
                        doc_id,
                        term.quantity.quote,
                        term.quantity.page,
                    ),
                )
            )
            if doc_id in extractions_by_doc:
                _add_evidenced_header(
                    citations,
                    doc_id,
                    extractions_by_doc[doc_id],
                    "effective_date",
                    evidence_checks,
                )

        if finding.field == "unit_price" and term.unit_price.quote:
            doc_id = term.unit_price.source_document or ""
            citations.append(
                EvidenceCitation(
                    document_id=doc_id,
                    field=f"{term.sku}.unit_price",
                    quote=term.unit_price.quote,
                    page=term.unit_price.page or 1,
                    status=term.unit_price.status,
                    quote_found_on_page=_quote_verified(
                        evidence_checks,
                        doc_id,
                        term.unit_price.quote,
                        term.unit_price.page,
                    ),
                )
            )
            if doc_id in extractions_by_doc:
                _add_evidenced_header(
                    citations,
                    doc_id,
                    extractions_by_doc[doc_id],
                    "currency",
                    evidence_checks,
                )

        if finding.field in ("discount_percent", "discount_end_date"):
            if term.discount_percent.quote and term.discount_percent.source_document:
                doc_id = term.discount_percent.source_document
                citations.append(
                    EvidenceCitation(
                        document_id=doc_id,
                        field=f"{term.sku}.discount_percent",
                        quote=term.discount_percent.quote,
                        page=term.discount_percent.page or 1,
                        status=term.discount_percent.status,
                        quote_found_on_page=_quote_verified(
                            evidence_checks,
                            doc_id,
                            term.discount_percent.quote,
                            term.discount_percent.page,
                        ),
                    )
                )
            elif term.unit_price.quote and term.unit_price.source_document:
                # Unstated narrative discount: point reviewer to the pricing clause
                # where the SKU is defined without a discount mention.
                doc_id = term.unit_price.source_document
                citations.append(
                    EvidenceCitation(
                        document_id=doc_id,
                        field=f"{term.sku}.unit_price (discount unstated)",
                        quote=term.unit_price.quote,
                        page=term.unit_price.page or 1,
                        status="unknown",
                        quote_found_on_page=_quote_verified(
                            evidence_checks,
                            doc_id,
                            term.unit_price.quote,
                            term.unit_price.page,
                        ),
                    )
                )

            for src in term.discount_end_date.sources:
                citations.append(
                    EvidenceCitation(
                        document_id=src.document_id,
                        field=src.field,
                        quote=src.quote,
                        page=src.page,
                        status="derived",
                        quote_found_on_page=_quote_verified(
                            evidence_checks,
                            src.document_id,
                            src.quote,
                            src.page,
                        ),
                    )
                )

        if finding.field == "currency":
            for doc_id, ext in extractions_by_doc.items():
                _add_evidenced_header(
                    citations, doc_id, ext, "currency", evidence_checks
                )

        if finding.field == "billing_frequency":
            freq = frequency_for_term(term, records)
            if freq.quote and freq.source_document:
                citations.append(
                    EvidenceCitation(
                        document_id=freq.source_document,
                        field="billing_frequency",
                        quote=freq.quote,
                        page=freq.page or 1,
                        status=freq.status,
                        quote_found_on_page=_quote_verified(
                            evidence_checks,
                            freq.source_document,
                            freq.quote,
                            freq.page,
                        ),
                    )
                )
            else:
                # Attach both window cadence and any amendment cadence quote that
                # triggered an unverified/conflicting frequency hold.
                for doc_id, ext in extractions_by_doc.items():
                    if ext.billing_frequency is not None:
                        _add_evidenced_header(
                            citations,
                            doc_id,
                            ext,
                            "billing_frequency",
                            evidence_checks,
                            status=(
                                "unknown"
                                if ext.document_type.value == DocumentType.AMENDMENT
                                else "explicit"
                            ),
                        )

    return _dedupe_citations(citations)


def citations_for_one_time_finding(
    finding: OneTimeFinding,
    extractions_by_doc: dict[str, ExtractedDocument],
    evidence_checks: dict[str, list[dict]],
) -> tuple[EvidenceCitation, ...]:
    """Build ordered contract citations supporting one one-time fee/credit finding."""
    citations: list[EvidenceCitation] = []
    for doc_id, ext in extractions_by_doc.items():
        for idx, charge in enumerate(ext.one_time_charges):
            if (
                charge.kind.value == finding.kind
                and charge.description.value == finding.description
            ):
                for sub_attr in ("description", "amount", "kind"):
                    ev = getattr(charge, sub_attr)
                    citations.append(
                        EvidenceCitation(
                            document_id=doc_id,
                            field=f"one_time_charges[{idx}].{sub_attr}",
                            quote=ev.quote,
                            page=ev.page,
                            status="explicit",
                            quote_found_on_page=_quote_verified(
                                evidence_checks, doc_id, ev.quote, ev.page
                            ),
                        )
                    )
                _add_evidenced_header(
                    citations, doc_id, ext, "effective_date", evidence_checks
                )
    return _dedupe_citations(citations)


def citations_for_schedule_finding(
    finding: ScheduleFinding,
    terms: Sequence[ReconstructedTerm],
    extractions_by_doc: dict[str, ExtractedDocument],
    evidence_checks: dict[str, list[dict]],
) -> tuple[EvidenceCitation, ...]:
    """Attach SKU price/quantity/cadence citations for a period schedule variance."""
    citations: list[EvidenceCitation] = []
    for term in terms:
        if term.sku == finding.sku and _overlaps(
            term.start_date, term.end_date, finding.period_start, finding.period_end
        ):
            for attr_name, sv in (
                ("quantity", term.quantity),
                ("unit_price", term.unit_price),
                ("discount_percent", term.discount_percent),
            ):
                if sv.quote and sv.source_document:
                    citations.append(
                        EvidenceCitation(
                            document_id=sv.source_document,
                            field=f"{term.sku}.{attr_name}",
                            quote=sv.quote,
                            page=sv.page or 1,
                            status=sv.status,
                            quote_found_on_page=_quote_verified(
                                evidence_checks,
                                sv.source_document,
                                sv.quote,
                                sv.page,
                            ),
                        )
                    )
    for doc_id, ext in extractions_by_doc.items():
        if ext.billing_frequency is not None:
            _add_evidenced_header(
                citations, doc_id, ext, "billing_frequency", evidence_checks
            )
    return _dedupe_citations(citations)


def render_highlighted_pdf_page(
    pdf_path: str | Path,
    page_number: int = 1,
    quotes: Sequence[str] = (),
    dpi: int = 150,
) -> tuple[bytes, int, int]:
    """Render a 1-based PDF page to PNG bytes with in-memory quote highlights.

    Opens the PDF from bytes so the file on disk is never modified. If a multi-line
    quote (such as ``"Discount\\nNone"``) does not match as one contiguous block,
    searches its non-empty lines individually so table header + cell quotes still
    highlight visibly for human verification.

    Returns ``(png_bytes, total_pages, matched_rect_count)``.
    """
    pdf_bytes = Path(pdf_path).read_bytes()
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        total_pages = len(doc)
        if total_pages == 0:
            raise ValueError(f"PDF has no pages: {pdf_path}")
        if not 1 <= page_number <= total_pages:
            raise ValueError(
                f"Page {page_number} out of range for {pdf_path} (1..{total_pages})"
            )

        page = doc[page_number - 1]
        matched_rects = 0

        for raw_quote in quotes:
            if not raw_quote or not raw_quote.strip():
                continue
            cleaned = " ".join(raw_quote.split())
            rects = page.search_for(cleaned)
            if not rects and "\n" in raw_quote:
                for part in raw_quote.splitlines():
                    part_clean = part.strip()
                    if len(part_clean) >= 2:
                        rects.extend(page.search_for(part_clean))

            for rect in rects:
                matched_rects += 1
                padded = pymupdf.Rect(
                    rect.x0 - 2.0,
                    rect.y0 - 1.5,
                    rect.x1 + 2.0,
                    rect.y1 + 1.5,
                )
                page.draw_rect(
                    padded,
                    color=(0.82, 0.45, 0.02),
                    fill=(1.0, 0.91, 0.38),
                    fill_opacity=0.36,
                    width=1.3,
                    overlay=True,
                )

        pix = page.get_pixmap(dpi=dpi, alpha=False)
        return pix.tobytes("png"), total_pages, matched_rects
