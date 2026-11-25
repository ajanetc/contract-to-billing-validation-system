"""Prepare or run one contract extraction."""

import argparse
from pathlib import Path

from anthropic import Anthropic

from contract_billing.config import load_api_key
from contract_billing.pdf_reader import read_pdf_pages
from contract_billing.prompts import build_prompt
from contract_billing.review_extraction import review_saved_extraction
from contract_billing.runner import run_extraction


def main():
    parser = argparse.ArgumentParser(
        description="Prepare or run one contract extraction."
    )
    parser.add_argument("pdf_path", help="Path to the contract PDF")
    parser.add_argument("--version", choices=["A", "B"], required=True)
    parser.add_argument("--model", required=True, help="Claude model ID")
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually call the API; this can incur a charge.",
    )
    args = parser.parse_args()

    pdf_path = Path(args.pdf_path)
    pages = read_pdf_pages(pdf_path)
    prompt = build_prompt(pages, args.version)

    print(f"Document: {pdf_path.name}")
    print(f"Pages: {len(pages)}")
    print(f"Prompt version: {args.version}")
    print(f"Model: {args.model}")
    print(f"Prompt characters: {len(prompt)}")

    if not args.execute:
        print("DRY RUN: No API request was sent.")
        return

    # Disable automatic SDK retries so an uncertain request isn't
    # repeated without our review.
    client = Anthropic(api_key=load_api_key(), max_retries=0)

    result, was_cached = run_extraction(
        client=client,
        pages=pages,
        document_id=pdf_path.stem,
        version=args.version,
        model=args.model,
        results_dir="results/extractions",
    )

    print("Result:", "loaded from cache" if was_cached else "saved")
    if result.get("elapsed_seconds") is not None:
        print(f"Elapsed seconds: {result['elapsed_seconds']:.3f}")
    print("Token usage:", result["response"].get("usage", {}))

    review = review_saved_extraction(result, pages)
    parse_passed = review.get("parse_passed", review["validation_passed"])
    strict_passed = review.get(
        "strict_conversion_passed",
        review["validation_passed"],
    )

    print("Format parsing passed:", parse_passed)
    print("Strict billing conversion passed:", strict_passed)

    if parse_passed:
        checks = review["evidence_checks"]
        found = sum(check["quote_found"] for check in checks)
        print(f"Quotes found on stated pages: {found}/{len(checks)}")
        if not strict_passed:
            print(
                "Strict conversion note:",
                review.get("strict_conversion_error")
                or review.get("validation_error"),
            )
    else:
        print(
            "Validation issue:",
            review.get("parse_error") or review.get("validation_error"),
        )


if __name__ == "__main__":
    main()