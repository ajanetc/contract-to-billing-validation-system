from pathlib import Path

import pymupdf
import pytest

from contract_billing.pdf_reader import read_pdf_pages


def test_reads_text_with_page_numbers():
    pdf_path = (
        Path(__file__).resolve().parents[1]
        / "data"
        / "documents"
        / "OF-2025-0001.pdf"
    )

    pages = read_pdf_pages(pdf_path)

    assert len(pages) == 2
    assert pages[0]["page"] == 1
    assert pages[1]["page"] == 2
    assert "Order Summary" in pages[0]["text"]
    assert "Pricing Schedule" in pages[1]["text"]


def test_rejects_a_page_without_readable_text(tmp_path):
    pdf_path = tmp_path / "blank.pdf"

    with pymupdf.open() as document:
        document.new_page()
        document.save(str(pdf_path))

    with pytest.raises(ValueError, match="No readable text on page 1"):
        read_pdf_pages(pdf_path)