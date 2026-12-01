"""Run Day 4 evaluation on saved extractions: accuracy ranges, Prompt A/B, E2E, and routing."""

import argparse
import csv
import json
from pathlib import Path

from contract_billing.evaluation import (
    DEFAULT_RESULTS_DIR,
    compare_prompt_versions,
    evaluate_end_to_end_vs_truth,
    evaluate_saved_extractions,
    load_saved_by_doc,
)
from contract_billing.pdf_reader import read_pdf_pages
from contract_billing.prompts import PROMPT_REVISION
from contract_billing.routing import (
    compute_document_review_label,
    extract_routing_features,
    run_routing_experiment,
)


def _fmt_interval(iv) -> str:
    if iv.total == 0:
        return "n/a (0/0)"
    return (
        f"{iv.accuracy * 100:.1f}% "
        f"[{iv.ci_low * 100:.1f}%, {iv.ci_high * 100:.1f}%] "
        f"({iv.correct}/{iv.total})"
    )


def build_markdown_report(
    model: str,
    revision: str,
    results_dir: str | Path | None = DEFAULT_RESULTS_DIR,
    data_dir: str | Path = "data",
) -> str:
    data_path = Path(data_dir)
    summary_a = evaluate_saved_extractions(
        data_dir=data_path,
        results_dir=results_dir,
        model=model,
        prompt_revision=revision,
        prompt_version="A",
    )
    summary_b = evaluate_saved_extractions(
        data_dir=data_path,
        results_dir=results_dir,
        model=model,
        prompt_revision=revision,
        prompt_version="B",
    )
    ab = compare_prompt_versions(summary_a, summary_b)
    e2e = evaluate_end_to_end_vs_truth(
        data_dir=data_path,
        results_dir=results_dir,
        model=model,
        prompt_revision=revision,
        prompt_version="A",
    )

    ak_by_doc = {
        d["doc_id"]: d
        for d in json.loads(
            (data_path / "answer_key.json").read_text(encoding="utf-8")
        )["documents"]
    }
    with (data_path / "documents_index.csv").open(newline="", encoding="utf-8") as fh:
        idx_by_doc = {r["doc_id"]: r for r in csv.DictReader(fh)}
    total_corpus_docs = len(idx_by_doc)

    saved_a = load_saved_by_doc(
        results_dir=results_dir,
        model=model,
        prompt_revision=revision,
        prompt_version="A",
        data_dir=data_path,
    )
    routing_rows = []
    for doc_id in sorted(saved_a):
        idx_row = idx_by_doc[doc_id]
        pages = read_pdf_pages(data_path / idx_row["file"])
        feats = extract_routing_features(
            doc_id, idx_row["family_id"], saved_a[doc_id], pages
        )
        label = compute_document_review_label(
            doc_id,
            idx_row["family_id"],
            saved_a[doc_id],
            pages,
            ak_by_doc[doc_id],
        )
        routing_rows.append(
            {
                "doc_id": doc_id,
                "family_id": idx_row["family_id"],
                "y_true": label,
                **feats,
            }
        )
    routing = run_routing_experiment(routing_rows)

    positive_doc_ids = {r["doc_id"] for r in routing_rows if r["y_true"] == 1}
    rec_by_doc = {r.doc_id: r for r in summary_a.document_records}
    error_modes: set[str] = set()
    for doc_id in sorted(positive_doc_ids):
        rec = rec_by_doc.get(doc_id)
        if rec is None:
            continue
        if not rec.parse_passed:
            error_modes.add("schema/JSON parse failure")
            continue
        if rec.missing_record_count > 0:
            error_modes.add(f"{rec.document_type} missing record")
        for iss in rec.issues:
            kind = iss.get("kind")
            if kind == "incorrect_field":
                if iss.get("expected") is None:
                    error_modes.add(
                        f"{rec.document_type} spurious `{iss['field']}`"
                    )
                else:
                    error_modes.add(
                        f"{rec.document_type} `{iss['field']}` value mismatch"
                    )
            elif kind == "missing_explicit_field":
                error_modes.add(
                    f"{rec.document_type} missing `{iss['field']}`"
                )
            elif kind == "unexpected_record":
                error_modes.add(
                    f"{rec.document_type} unexpected `{iss['section']}` record"
                )
            elif kind == "ambiguous_record":
                error_modes.add(
                    f"{rec.document_type} duplicate `{iss['section']}` record"
                )

    if len(error_modes) == 1:
        observed_mode = next(iter(error_modes))
        error_mode_sentence = (
            f"All `{routing.n_positive_documents}` true field/record error document(s) "
            f"in this batch share a single homogeneous failure mode ({observed_mode})."
        )
    elif len(error_modes) > 1:
        modes_str = ", ".join(sorted(error_modes))
        error_mode_sentence = (
            f"Observed `{len(error_modes)}` distinct error modes across "
            f"`{routing.n_positive_documents}` positive document(s): {modes_str}."
        )
    else:
        error_mode_sentence = (
            "No true field/record extraction errors were observed in this batch."
        )

    lines = [
        "# Day 4 Evaluation Report (Synthetic Benchmark)",
        "",
        f"- **Model:** `{model}`",
        f"- **Prompt revision:** `{revision}`",
        f"- **Prompt A documents evaluated:** `{summary_a.documents_evaluated}` of `{total_corpus_docs}`",
        f"- **Prompt B documents evaluated:** `{summary_b.documents_evaluated}` of `{total_corpus_docs}`",
        "",
        "> All contracts, customers, and billing setups are synthetic. Results below reflect an experimental evaluation on saved responses, not production claims.",
        "",
        "## 1. Prompt A Extraction Accuracy (95% Wilson Ranges)",
        "",
        f"- **Schema parse rate:** `{summary_a.parse_passed_count}/{summary_a.documents_evaluated}`",
        f"- **Documents with 100% quotes verified on stated PDF page:** `{summary_a.all_quotes_verified_count}/{summary_a.documents_evaluated}`",
        f"- **Record-level anomalies (missing / unexpected / ambiguous):** `{summary_a.missing_record_count} / {summary_a.unexpected_record_count} / {summary_a.ambiguous_record_count}`",
        f"- **Overall field accuracy (including answer-key `0` discount placeholders):** {_fmt_interval(summary_a.overall_accuracy)}",
        f"- **Explicitly evidenced field accuracy:** {_fmt_interval(summary_a.explicit_field_accuracy)}",
        f"- **Total tokens & estimated API cost:** `{summary_a.total_input_tokens:,}` in / `{summary_a.total_output_tokens:,}` out (`${summary_a.total_estimated_cost_usd}`)",
        f"- **Mean latency (`elapsed_seconds`):** `{summary_a.mean_elapsed_seconds}s` across `{summary_a.elapsed_recorded_count}` timed calls",
        "",
        "> *Scoring note:* `applicable_fields` equals non-null ground-truth fields plus any spurious non-null predictions on absent clauses. Wilson 95% intervals treat field trials as i.i.d. approximations across documents.",
        "",
        "### By Document Type",
        "| Document Type | Accuracy [95% CI] (Correct / Applicable) |",
        "|---|---|",
    ]
    for k, iv in summary_a.by_document_type.items():
        lines.append(f"| `{k}` | {_fmt_interval(iv)} |")

    lines += [
        "",
        "### By Layout",
        "| Layout | Accuracy [95% CI] (Correct / Applicable) |",
        "|---|---|",
    ]
    for k, iv in summary_a.by_layout.items():
        lines.append(f"| `{k}` | {_fmt_interval(iv)} |")

    lines += [
        "",
        "### By Language",
        "| Language | Accuracy [95% CI] (Correct / Applicable) |",
        "|---|---|",
    ]
    for k, iv in summary_a.by_language.items():
        lines.append(f"| `{k}` | {_fmt_interval(iv)} |")

    lines += [
        "",
        "### By Field",
        "| Field | Accuracy [95% CI] (Correct / Applicable) |",
        "|---|---|",
    ]
    for k, iv in summary_a.by_field.items():
        lines.append(f"| `{k}` | {_fmt_interval(iv)} |")

    lines += [
        "",
        "## 2. Prompt A vs. Prompt B (Paired Documents)",
        "",
        f"Paired documents (`N = {len(ab['paired_document_ids'])}`): "
        + (", ".join(f"`{d}`" for d in ab["paired_document_ids"]) or "none"),
        "",
        "| Metric | Prompt A | Prompt B |",
        "|---|---|---|",
        f"| Parse passed | `{ab['version_A']['parse_passed']}/{ab['version_A']['documents']}` | `{ab['version_B']['parse_passed']}/{ab['version_B']['documents']}` |",
        f"| All quotes verified | `{ab['version_A']['all_quotes_verified']}/{ab['version_A']['documents']}` | `{ab['version_B']['all_quotes_verified']}/{ab['version_B']['documents']}` |",
        f"| Overall field accuracy | {_fmt_interval(ab['version_A']['overall_accuracy'])} | {_fmt_interval(ab['version_B']['overall_accuracy'])} |",
        f"| Explicit field accuracy | {_fmt_interval(ab['version_A']['explicit_field_accuracy'])} | {_fmt_interval(ab['version_B']['explicit_field_accuracy'])} |",
        f"| Record anomalies (missing / unexpected / ambiguous) | `{ab['version_A']['missing_records']} / {ab['version_A']['unexpected_records']} / {ab['version_A']['ambiguous_records']}` | `{ab['version_B']['missing_records']} / {ab['version_B']['unexpected_records']} / {ab['version_B']['ambiguous_records']}` |",
        f"| Mean input / output tokens | `{ab['version_A']['mean_input_tokens']} / {ab['version_A']['mean_output_tokens']}` | `{ab['version_B']['mean_input_tokens']} / {ab['version_B']['mean_output_tokens']}` |",
        f"| Estimated cost (USD) | `${ab['version_A']['total_cost_usd']}` | `${ab['version_B']['total_cost_usd']}` |",
        f"| Mean elapsed seconds | `{ab['version_A']['mean_elapsed_seconds'] or 'not recorded in earlier cache'}` | `{ab['version_B']['mean_elapsed_seconds'] or 'not recorded in earlier cache'}` |",
        "",
        "## 3. End-to-End Test: True Terms vs. AI-Extracted Terms",
        "",
        f"- **Complete families evaluated (`N = {len(e2e.evaluated_families)}`):** "
        + (", ".join(f"`{f}`" for f in e2e.evaluated_families) or "none"),
        f"- **Blocked families (evidence/parse gate, `{len(e2e.blocked_families)}`):** `{e2e.blocked_families or 'none'}`",
        f"- **True planted errors in evaluated families (`{len(e2e.true_planted_error_ids)}`):** "
        + (", ".join(f"`{e}`" for e in e2e.true_planted_error_ids) or "none"),
        f"- **True modeled charge variance:** `{dict(e2e.true_charge_exposure_by_currency)}`",
        "",
        "| Mode | Cause Identified (`Caught`) | Cause Unidentified | Routed to Review (Not Auto-Detected) | Silently Missed | False Alarms | Families Sent to Review | Quantified Charge Variance | Gross Family Variance Gap |",
        "|---|---:|---:|---:|---:|---:|---:|---|---|",
        f"| **Automatic** *(mismatch findings only)* | `{e2e.without_human_review.planted_errors_caught}/{e2e.without_human_review.planted_errors_total}` | `{len(e2e.without_human_review.detected_cause_unidentified)}` | `{len(e2e.without_human_review.routed_to_review_not_detected)}` (`{list(e2e.without_human_review.routed_to_review_not_detected) or 'none'}`) | `{len(e2e.without_human_review.missed_errors)}` (`{list(e2e.without_human_review.missed_errors) or 'none'}`) | `{e2e.without_human_review.false_alarm_count}` | `0/{len(e2e.evaluated_families)}` | `{e2e.without_human_review.quantified_charge_exposure_by_currency}` | `{e2e.without_human_review.gross_family_exposure_gap_by_currency or 'none'}` |",
        f"| **Simulated perfect review** *(mismatch + needs_review; reference recovery on reviewed families)* | `{e2e.with_human_review.planted_errors_caught}/{e2e.with_human_review.planted_errors_total}` | `{len(e2e.with_human_review.detected_cause_unidentified)}` | `{len(e2e.with_human_review.routed_to_review_not_detected)}` (`{list(e2e.with_human_review.routed_to_review_not_detected) or 'none'}`) | `{len(e2e.with_human_review.missed_errors)}` (`{list(e2e.with_human_review.missed_errors) or 'none'}`) | `{e2e.with_human_review.false_alarm_count}` | `{e2e.with_human_review.families_sent_to_review}/{len(e2e.evaluated_families)}` | `{e2e.with_human_review.quantified_charge_exposure_by_currency}` | `{e2e.with_human_review.gross_family_exposure_gap_by_currency or 'none'}` |",
        "",
        "## 4. Review Routing Experiment (Rule Baselines vs. StratifiedGroupKFold Logistic Regression)",
        "",
        f"- **Dataset:** `{routing.n_documents}` documents across `{routing.n_families}` families (`{routing.n_positive_documents}` documents with a true field/record extraction error against `answer_key.json`).",
        f"- **Cross-validation:** `{routing.n_folds}`-fold `StratifiedGroupKFold` grouped by `family_id` ({routing.note})",
        f"- **Interpretation note:** {error_mode_sentence} `rule_domain_invariants_in_sample` intentionally also routes `{routing.rule_domain_invariants.fp}` value-accurate documents with unverified PDF quotes or underived discount end dates as governance/audit holds (counted here as `FP` against value-only `y_true`).",
        "",
        "| Router | Precision | Recall (% Errors Caught) | F1 | % Sent to Review | TP / FP / TN / FN |",
        "|---|---:|---:|---:|---:|---|",
    ]
    models_to_show = [routing.rule_quote_and_null]
    if routing.logistic_regression_cv is not None:
        models_to_show.append(routing.logistic_regression_cv)
    models_to_show.append(routing.rule_domain_invariants)
    for m in models_to_show:
        lines.append(
            f"| `{m.name}` | `{m.precision * 100:.1f}%` | `{m.share_of_errors_caught * 100:.1f}%` | "
            f"`{m.f1:.3f}` | `{m.share_sent_to_review * 100:.1f}%` | "
            f"`{m.tp} / {m.fp} / {m.tn} / {m.fn}` |"
        )
    if routing.feature_weights:
        top_feats = list(routing.feature_weights.items())[:6]
        lines += [
            "",
            "**Top standardized logistic regression coefficients (`|w|`):** "
            + ", ".join(f"`{k}` (`{v:+.3f}`)" for k, v in top_feats),
        ]

    lines += [
        "",
        "## 5. Observed Failure Patterns & Proposed Fixes",
        "",
    ]
    for pat in summary_a.failure_patterns:
        docs_str = ", ".join(f"`{d}`" for d in pat.affected_documents)
        lines.append(
            f"- **{pat.title}** (`{pat.count}` occurrence(s) across {docs_str}): {pat.proposed_fix}"
        )

    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="claude-sonnet-4-6")
    parser.add_argument("--revision", default=PROMPT_REVISION)
    parser.add_argument(
        "--results-dir",
        default=DEFAULT_RESULTS_DIR,
        help=(
            "Directory of cached extraction JSON files "
            "(falls back to data/saved_extractions_prompt_{a,b}.json when absent)."
        ),
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Optional path to write Markdown report (e.g. reports/day4_evaluation.md)",
    )
    args = parser.parse_args(argv)

    report_md = build_markdown_report(
        model=args.model,
        revision=args.revision,
        results_dir=args.results_dir,
    )
    print(report_md)
    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report_md, encoding="utf-8")
        print(f"Saved report to {out_path}")


if __name__ == "__main__":
    main()
