"""Prepare or run batch contract extractions with caching and spend caps.

Defaults to a dry run unless --execute is supplied.
"""

import argparse
import csv
import json
import time
from decimal import Decimal
from pathlib import Path

from anthropic import Anthropic

from contract_billing.config import load_api_key
from contract_billing.extractor import MAX_OUTPUT_TOKENS
from contract_billing.pdf_reader import read_pdf_pages
from contract_billing.prompts import build_prompt
from contract_billing.result_store import make_run_id
from contract_billing.review_extraction import review_saved_extraction
from contract_billing.runner import run_extraction

# Approximate reference rates per million tokens (USD) for dry-run budgeting.
DEFAULT_INPUT_USD_PER_MTOK = Decimal("3.00")
DEFAULT_OUTPUT_USD_PER_MTOK = Decimal("15.00")
EST_OUTPUT_TOKENS_PER_DOC = 850


def _compute_run_id(document_id: str, prompt: str, model: str) -> str:
    request_details = json.dumps(
        {
            "document_id": document_id,
            "prompt": prompt,
            "max_tokens": MAX_OUTPUT_TOKENS,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return make_run_id(model, request_details)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Size or execute batch contract extractions safely."
    )
    parser.add_argument("--version", choices=("A", "B"), required=True)
    parser.add_argument("--model", default="claude-sonnet-4-6")
    parser.add_argument(
        "--families",
        nargs="*",
        help="Optional list of family IDs (e.g. F001 F005); omit for all families",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum number of uncached API requests to send",
    )
    parser.add_argument(
        "--delay-seconds",
        type=float,
        default=0.4,
        help="Pause between uncached API calls (default: 0.4s)",
    )
    parser.add_argument(
        "--results-dir",
        default="results/extractions",
        help="Directory for cached extraction JSON files",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually send uncached API requests; incurs API charges.",
    )
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    if args.limit is not None and args.limit < 1:
        raise ValueError("--limit must be at least 1")

    data_dir = Path("data")
    results_dir = Path(args.results_dir)
    with (data_dir / "documents_index.csv").open(
        newline="", encoding="utf-8"
    ) as fh:
        index_rows = list(csv.DictReader(fh))

    if args.families:
        wanted = set(args.families)
        index_rows = [r for r in index_rows if r["family_id"] in wanted]
        if not index_rows:
            raise ValueError(f"No documents matched families: {sorted(wanted)}")

    cached_docs = []
    pending_docs = []
    uncached_plan = []

    for row in index_rows:
        doc_id = row["doc_id"]
        pdf_path = data_dir / row["file"]
        pages = read_pdf_pages(pdf_path)
        prompt = build_prompt(pages, args.version)
        run_id = _compute_run_id(doc_id, prompt, args.model)
        result_path = results_dir / f"{run_id}.json"
        pending_path = results_dir / f"{run_id}.pending"

        if result_path.exists():
            cached_docs.append(doc_id)
        elif pending_path.exists():
            pending_docs.append(doc_id)
        else:
            uncached_plan.append((row, pages, len(prompt)))

    planned = (
        uncached_plan[: args.limit]
        if args.limit is not None
        else uncached_plan
    )
    est_input_tokens = sum(round(chars / 3.1) for _, _, chars in planned)
    est_output_tokens = len(planned) * EST_OUTPUT_TOKENS_PER_DOC
    est_cost = (
        Decimal(est_input_tokens) * DEFAULT_INPUT_USD_PER_MTOK
        + Decimal(est_output_tokens) * DEFAULT_OUTPUT_USD_PER_MTOK
    ) / Decimal("1000000")

    print(f"Prompt version: {args.version} | Model: {args.model}")
    print(f"Documents selected: {len(index_rows)}")
    print(f"  Already cached:   {len(cached_docs)}")
    print(f"  Pending markers:  {len(pending_docs)}")
    print(f"  Uncached total:   {len(uncached_plan)}")
    print(f"  Planned to run:   {len(planned)}")
    print(
        f"Estimated new tokens: ~{est_input_tokens:,} input + "
        f"~{est_output_tokens:,} output (~${est_cost:.2f} at Sonnet reference rates)"
    )

    if pending_docs:
        print("Pending markers skipped (review manually):", ", ".join(pending_docs))

    if not args.execute:
        print("DRY RUN: No API requests were sent.")
        return

    if not planned:
        print("Nothing to execute; all selected non-pending documents are cached.")
        return

    client = Anthropic(api_key=load_api_key(), max_retries=0)
    completed = 0

    for idx, (row, pages, _) in enumerate(planned, start=1):
        doc_id = row["doc_id"]
        if idx > 1 and args.delay_seconds > 0:
            time.sleep(args.delay_seconds)

        result, was_cached = run_extraction(
            client=client,
            pages=pages,
            document_id=doc_id,
            version=args.version,
            model=args.model,
            results_dir=results_dir,
        )
        review = review_saved_extraction(result, pages)
        checks = review["evidence_checks"]
        found = sum(c["quote_found"] for c in checks)
        elapsed = result.get("elapsed_seconds")
        elapsed_str = f"{elapsed:.2f}s" if elapsed is not None else "n/a"
        print(
            f"[{idx}/{len(planned)}] {doc_id} ({row['family_id']}): "
            f"{'cached' if was_cached else 'saved'} in {elapsed_str} | "
            f"parse={review['parse_passed']} | quotes={found}/{len(checks)}"
        )
        completed += 1

    print(f"Batch complete: {completed} document(s) processed.")


if __name__ == "__main__":
    main()
