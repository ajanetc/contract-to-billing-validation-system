"""Run an extraction request and save its complete response."""

import json
import time
from pathlib import Path

from contract_billing.extractor import MAX_OUTPUT_TOKENS, request_extraction
from contract_billing.prompts import PROMPT_REVISION, build_prompt
from contract_billing.result_store import load_result, make_run_id, save_result


def run_extraction(
    client,
    pages: list[dict],
    document_id: str,
    version: str,
    model: str,
    results_dir: str | Path,
) -> tuple[dict, bool]:
    """Return (result, was_cached)."""
    prompt = build_prompt(pages, version)

    # Include the settings that define this request in its fingerprint.
    request_details = json.dumps(
        {
            "document_id": document_id,
            "prompt": prompt,
            "max_tokens": MAX_OUTPUT_TOKENS,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    run_id = make_run_id(model, request_details)

    results_dir = Path(results_dir)
    results_dir.mkdir(parents=True, exist_ok=True)
    result_path = results_dir / f"{run_id}.json"
    marker_path = results_dir / f"{run_id}.pending"

    # A saved result takes priority, even if a pending marker remains.
    saved = load_result(result_path)
    if saved is not None:
        return saved, True

    # Prevent an automatic repeat if the outcome is uncertain.
    try:
        with marker_path.open("x", encoding="utf-8") as marker:
            marker.write("Request started; review before retrying.\n")
    except FileExistsError:
        raise RuntimeError(
            "This request is pending or had an uncertain outcome. "
            "Review it before retrying."
        ) from None

    started = time.perf_counter()
    response = request_extraction(client, pages, version, model)
    elapsed_seconds = round(time.perf_counter() - started, 3)

    result = {
        "document_id": document_id,
        "prompt_version": version,
        "prompt_revision": PROMPT_REVISION,
        "model": model,
        "max_tokens": MAX_OUTPUT_TOKENS,
        "elapsed_seconds": elapsed_seconds,
        "response": response.model_dump(mode="json"),
    }

    save_result(result_path, result)
    marker_path.unlink()

    return result, False