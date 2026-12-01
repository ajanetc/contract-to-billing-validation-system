"""Review saved pilot responses against the answer key."""

import argparse
import json
from collections import Counter
from pathlib import Path

from contract_billing.evaluate_extraction import score_header_fields
from contract_billing.evaluation import DEFAULT_RESULTS_DIR, load_saved_by_doc
from contract_billing.pdf_reader import read_pdf_pages
from contract_billing.record_evaluation import (
    score_line_items,
    score_one_time_charges,
)
from contract_billing.review_extraction import review_saved_extraction
from contract_billing.validate_extraction import parse_saved_extraction


def show_scores(title, scores):
    print(f"\n{title}: {dict(Counter(s['status'] for s in scores))}")

    for score in scores:
        if score["status"] in ("missing", "incorrect"):
            record = score.get("record")
            label = f"{record} / {score['field']}" if record else score["field"]
            print(
                f"  {label}: {score['status']} "
                f"(AI={score['predicted']}, answer={score['expected']})"
            )


def show_records(title, result):
    show_scores(title, result["field_scores"])

    for category in (
        "missing_records",
        "unexpected_records",
        "ambiguous_records",
    ):
        if result[category]:
            print(f"  {category}: {result[category]}")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Evaluate saved responses for one pilot document."
    )
    parser.add_argument("document_id")
    parser.add_argument("--revision", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument(
        "--results-dir",
        default=DEFAULT_RESULTS_DIR,
        help=(
            "Directory containing saved extraction JSON files "
            "(falls back to data/saved_extractions_prompt_{a,b}.json when absent)."
        ),
    )
    args = parser.parse_args(argv)

    answer_key = json.loads(
        Path("data/answer_key.json").read_text(encoding="utf-8")
    )
    matching_docs = [
        doc for doc in answer_key["documents"]
        if doc["doc_id"] == args.document_id
    ]

    if len(matching_docs) != 1:
        raise ValueError("Expected exactly one document in the answer key.")

    document = matching_docs[0]
    answer = document["fields"]
    pages = read_pdf_pages(Path("data") / document["file"])

    saved = []
    results_path = Path(args.results_dir)
    if results_path.is_dir():
        for path in sorted(results_path.glob("*.json")):
            result = json.loads(path.read_text(encoding="utf-8"))
            if (
                result.get("document_id") == args.document_id
                and result.get("prompt_revision") == args.revision
                and result.get("model") == args.model
            ):
                saved.append(result)

    is_default_dir = results_path == Path(DEFAULT_RESULTS_DIR)

    for version in ("A", "B"):
        matches = [
            result for result in saved
            if result.get("prompt_version") == version
        ]
        if not matches and is_default_dir:
            fallback = load_saved_by_doc(
                results_dir=None,
                model=args.model,
                prompt_revision=args.revision,
                prompt_version=version,
            ).get(args.document_id)
            if fallback is not None:
                matches = [fallback]

        print(f"\n========== Prompt {version} ==========")

        if len(matches) != 1:
            print(f"Expected one saved response; found {len(matches)}.")
            continue

        result = matches[0]
        review = review_saved_extraction(result, pages)
        usage = result["response"].get("usage", {})

        print("Input tokens:", usage.get("input_tokens"))
        print("Output tokens:", usage.get("output_tokens"))
        print("Parse passed:", review["parse_passed"])
        print("Strict conversion passed:", review["strict_conversion_passed"])

        if not review["parse_passed"]:
            print("Parse error:", review["parse_error"])
            print("Field scoring unavailable for this response.")
            continue

        if not review["strict_conversion_passed"]:
            print("Strict conversion note:", review["strict_conversion_error"])

        checks = review["evidence_checks"]
        found = sum(check["quote_found"] for check in checks)
        print(f"Quotes found: {found}/{len(checks)}")

        for check in checks:
            if not check["quote_found"]:
                print(
                    f"  Quote not found: {check['field']}, "
                    f"page {check['page']}"
                )
                print(f"    Quote: {check['quote']!r}")

        extracted = parse_saved_extraction(result)
        header_scores = score_header_fields(extracted, answer)

        show_scores("Document fields", header_scores)

        start = next(
            score for score in header_scores
            if score["field"] == "service_start_date"
        )
        print(
            "  Service start:",
            start["predicted"],
            "| answer:",
            start["expected"],
            "| source:",
            start["source"],
        )

        show_records(
            "Product lines",
            score_line_items(extracted.line_items, answer["line_items"]),
        )
        show_records(
            "One-time charges",
            score_one_time_charges(
                extracted.one_time_charges,
                answer["one_time_charges"],
            ),
        )


if __name__ == "__main__":
    main()