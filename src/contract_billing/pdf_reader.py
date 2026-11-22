"""Read a contract PDF as page-numbered text."""

import argparse
from pathlib import Path

import pymupdf


def read_pdf_pages(pdf_path: str | Path) -> list[dict]:
    """Return each PDF page's number and text."""
    pages = []

    with pymupdf.open(str(pdf_path)) as document:
        if len(document) == 0:
            raise ValueError(f"PDF has no pages: {pdf_path}")

        for page_number, page in enumerate(document, start=1):
            text = page.get_text().strip()

            if not text:
                raise ValueError(
                    f"No readable text on page {page_number} of {pdf_path}"
                )

            pages.append({"page": page_number, "text": text})

    return pages


def main():
    parser = argparse.ArgumentParser(description="Read text from a PDF.")
    parser.add_argument("pdf_path", help="Path to the PDF to read")
    args = parser.parse_args()

    for page in read_pdf_pages(args.pdf_path):
        print(f"\n--- Page {page['page']} ---")
        print(page["text"])


if __name__ == "__main__":
    main()