"""Day 4 evaluation: accuracy ranges, Prompt A vs. B, failure patterns, and E2E comparison.

Uses answer_key.json, expected_terms.csv, expected_schedule.csv, and planted_errors.csv
strictly as scoring benchmarks—never as inputs to extraction or detection.
"""

from __future__ import annotations

import csv
import json
import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from .billing.comparison import compare_billing_setup
from .billing.exposure import (
    FamilyExposureSummary,
    estimate_one_time_exposures,
    estimate_recurring_exposures,
    summarize_family_exposure,
)
from .billing.family_validation import (
    ALL_RECURRING_FIELDS,
    FamilyValidationReport,
    validate_family_extractions,
)
from .billing.one_time_comparison import compare_one_time_items
from .evaluate_extraction import score_header_fields
from .pdf_reader import read_pdf_pages
from .prompts import PROMPT_REVISION
from .record_evaluation import score_line_items, score_one_time_charges
from .review_extraction import review_saved_extraction
from .validate_extraction import parse_saved_extraction

ZERO = Decimal("0.00")
SONNET_INPUT_USD_PER_MTOK = Decimal("3.00")
SONNET_OUTPUT_USD_PER_MTOK = Decimal("15.00")


@dataclass(frozen=True)
class AccuracyInterval:
    correct: int
    total: int
    accuracy: float
    ci_low: float
    ci_high: float


@dataclass(frozen=True)
class DocumentEvalRecord:
    doc_id: str
    family_id: str
    document_type: str
    language: str
    layout: str
    parse_passed: bool
    strict_conversion_passed: bool
    quotes_found: int
    quotes_total: int
    all_quotes_found: bool
    correct_fields: int
    applicable_fields: int
    explicit_correct_fields: int
    explicit_applicable_fields: int
    incorrect_fields: int
    missing_fields: int
    unstated_zero_discount_count: int
    input_tokens: int
    output_tokens: int
    estimated_cost_usd: Decimal
    elapsed_seconds: float | None
    issues: tuple[dict, ...]


@dataclass(frozen=True)
class FailurePattern:
    pattern_id: str
    title: str
    count: int
    affected_documents: tuple[str, ...]
    proposed_fix: str


@dataclass(frozen=True)
class BatchExtractionSummary:
    model: str
    prompt_revision: str
    prompt_version: str
    documents_evaluated: int
    parse_passed_count: int
    all_quotes_verified_count: int
    strict_conversion_passed_count: int
    overall_accuracy: AccuracyInterval
    explicit_field_accuracy: AccuracyInterval
    by_field: dict[str, AccuracyInterval]
    by_document_type: dict[str, AccuracyInterval]
    by_layout: dict[str, AccuracyInterval]
    by_language: dict[str, AccuracyInterval]
    total_input_tokens: int
    total_output_tokens: int
    total_estimated_cost_usd: Decimal
    mean_elapsed_seconds: float | None
    elapsed_recorded_count: int
    failure_patterns: tuple[FailurePattern, ...]
    document_records: tuple[DocumentEvalRecord, ...]


@dataclass(frozen=True)
class EndToEndModeMetrics:
    mode: Literal_Mode  # "without_human_review" | "with_human_review"
    planted_errors_total: int
    planted_errors_caught: int
    missed_errors: tuple[str, ...]
    false_alarm_count: int
    families_sent_to_review: int
    quantified_charge_exposure_by_currency: dict[str, Decimal]
    unquantified_or_missed_charge_exposure_by_currency: dict[str, Decimal]


Literal_Mode = str


@dataclass(frozen=True)
class EndToEndComparison:
    evaluated_families: tuple[str, ...]
    blocked_families: dict[str, str]
    true_planted_error_ids: tuple[str, ...]
    true_charge_exposure_by_currency: dict[str, Decimal]
    true_cadence_exposure_by_currency: dict[str, Decimal]
    without_human_review: EndToEndModeMetrics
    with_human_review: EndToEndModeMetrics


def wilson_interval(
    correct: int,
    total: int,
    z: float = 1.96,
) -> AccuracyInterval:
    """Compute point accuracy and 95% Wilson score interval."""
    if total < 0 or correct < 0 or correct > total:
        raise ValueError(f"Invalid counts: correct={correct}, total={total}")
    if total == 0:
        return AccuracyInterval(0, 0, 0.0, 0.0, 0.0)

    p = correct / total
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    half_width = (
        z
        * math.sqrt((p * (1.0 - p) + z2 / (4.0 * total)) / total)
        / denom
    )
    low = max(0.0, round(center - half_width, 4))
    high = min(1.0, round(center + half_width, 4))
    return AccuracyInterval(
        correct=correct,
        total=total,
        accuracy=round(p, 4),
        ci_low=low,
        ci_high=high,
    )


def estimate_call_cost_usd(
    input_tokens: int,
    output_tokens: int,
    input_rate_per_mtok: Decimal = SONNET_INPUT_USD_PER_MTOK,
    output_rate_per_mtok: Decimal = SONNET_OUTPUT_USD_PER_MTOK,
) -> Decimal:
    raw = (
        Decimal(input_tokens) * input_rate_per_mtok
        + Decimal(output_tokens) * output_rate_per_mtok
    ) / Decimal("1000000")
    return raw.quantize(Decimal("0.0001"))


def load_saved_by_doc(
    results_dir: str | Path = "results/extractions",
    model: str = "claude-sonnet-4-6",
    prompt_revision: str = PROMPT_REVISION,
    prompt_version: str = "A",
) -> dict[str, dict]:
    by_doc: dict[str, dict] = {}
    for path in sorted(Path(results_dir).glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        if (
            payload.get("model") == model
            and payload.get("prompt_revision") == prompt_revision
            and payload.get("prompt_version") == prompt_version
        ):
            doc_id = payload["document_id"]
            if doc_id in by_doc:
                raise ValueError(f"Duplicate saved responses for {doc_id}")
            by_doc[doc_id] = payload
    return by_doc


def evaluate_saved_extractions(
    data_dir: str | Path = "data",
    results_dir: str | Path = "results/extractions",
    model: str = "claude-sonnet-4-6",
    prompt_revision: str = PROMPT_REVISION,
    prompt_version: str = "A",
) -> BatchExtractionSummary:
    """Score saved extractions against answer_key.json with subgroup ranges."""
    data_path = Path(data_dir)
    answer_key = json.loads(
        (data_path / "answer_key.json").read_text(encoding="utf-8")
    )
    ak_by_doc = {d["doc_id"]: d for d in answer_key["documents"]}

    with (data_path / "documents_index.csv").open(
        newline="", encoding="utf-8"
    ) as fh:
        index_by_doc = {r["doc_id"]: r for r in csv.DictReader(fh)}

    saved_by_doc = load_saved_by_doc(
        results_dir=results_dir,
        model=model,
        prompt_revision=prompt_revision,
        prompt_version=prompt_version,
    )

    field_counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    type_counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    layout_counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    lang_counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])

    total_correct = 0
    total_applicable = 0
    explicit_correct = 0
    explicit_applicable = 0

    pattern_docs: dict[str, set[str]] = defaultdict(set)
    pattern_occurrences: Counter = Counter()

    doc_records: list[DocumentEvalRecord] = []
    total_in_tok = 0
    total_out_tok = 0
    total_cost = Decimal("0.0000")
    elapsed_vals: list[float] = []

    for doc_id in sorted(saved_by_doc):
        saved = saved_by_doc[doc_id]
        idx_row = index_by_doc[doc_id]
        ak_doc = ak_by_doc[doc_id]
        exp_fields = ak_doc["fields"]
        ak_evidence_fields = {e["field"] for e in ak_doc["evidence"]}
        pages = read_pdf_pages(data_path / idx_row["file"])

        usage = saved.get("response", {}).get("usage", {})
        in_tok = int(usage.get("input_tokens") or 0)
        out_tok = int(usage.get("output_tokens") or 0)
        cost = estimate_call_cost_usd(in_tok, out_tok)
        total_in_tok += in_tok
        total_out_tok += out_tok
        total_cost += cost

        elapsed = saved.get("elapsed_seconds")
        if isinstance(elapsed, (int, float)):
            elapsed_vals.append(float(elapsed))

        review = review_saved_extraction(saved, pages)
        parse_ok = bool(review["parse_passed"])
        strict_ok = bool(review["strict_conversion_passed"])
        checks = review["evidence_checks"]
        q_found = sum(1 for c in checks if c["quote_found"])
        q_total = len(checks)
        all_q = parse_ok and q_total > 0 and q_found == q_total

        issues: list[dict] = []
        if not parse_ok:
            pattern_docs["parse_or_schema_failure"].add(doc_id)
            pattern_occurrences["parse_or_schema_failure"] += 1
            issues.append(
                {"kind": "parse_failure", "detail": review["parse_error"]}
            )
            doc_records.append(
                DocumentEvalRecord(
                    doc_id=doc_id,
                    family_id=idx_row["family_id"],
                    document_type=idx_row["document_type"],
                    language=idx_row["language"],
                    layout=idx_row["layout"],
                    parse_passed=False,
                    strict_conversion_passed=False,
                    quotes_found=0,
                    quotes_total=0,
                    all_quotes_found=False,
                    correct_fields=0,
                    applicable_fields=0,
                    explicit_correct_fields=0,
                    explicit_applicable_fields=0,
                    incorrect_fields=0,
                    missing_fields=0,
                    unstated_zero_discount_count=0,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    estimated_cost_usd=cost,
                    elapsed_seconds=elapsed,
                    issues=tuple(issues),
                )
            )
            continue

        for c in checks:
            if not c["quote_found"]:
                pattern_docs["cross_cell_or_missing_quote"].add(doc_id)
                pattern_occurrences["cross_cell_or_missing_quote"] += 1
                issues.append(
                    {
                        "kind": "missing_quote",
                        "field": c["field"],
                        "quote": c["quote"],
                        "page": c["page"],
                    }
                )

        extracted = parse_saved_extraction(saved)
        hdr_scores = score_header_fields(extracted, exp_fields)
        li_result = score_line_items(
            extracted.line_items, exp_fields["line_items"]
        )
        ot_result = score_one_time_charges(
            extracted.one_time_charges, exp_fields["one_time_charges"]
        )

        # Map SKU -> answer-key index to check if discount_percent was explicitly evidenced.
        sku_to_ak_idx = {
            item["sku"]: idx
            for idx, item in enumerate(exp_fields["line_items"])
        }

        doc_correct = 0
        doc_app = 0
        doc_exp_correct = 0
        doc_exp_app = 0
        doc_incorrect = 0
        doc_missing = 0
        doc_unstated_disc = 0

        tagged_scores = (
            [("header", s["field"], s) for s in hdr_scores]
            + [
                ("line_item", f"line_items.{s['field']}", s)
                for s in li_result["field_scores"]
            ]
            + [
                ("one_time", f"one_time_charges.{s['field']}", s)
                for s in ot_result["field_scores"]
            ]
        )

        for section, metric_field, s in tagged_scores:
            status = s["status"]
            if status == "not_applicable":
                continue

            is_unstated_zero_discount = False
            if (
                section == "line_item"
                and s["field"] == "discount_percent"
                and status == "missing"
                and str(s["expected"]) in ("0", "0.00")
            ):
                ak_idx = sku_to_ak_idx.get(s["record"])
                if (
                    ak_idx is not None
                    and f"line_items[{ak_idx}].discount_percent"
                    not in ak_evidence_fields
                ):
                    is_unstated_zero_discount = True

            doc_app += 1
            total_applicable += 1
            field_counts[metric_field][1] += 1
            type_counts[idx_row["document_type"]][1] += 1
            layout_counts[idx_row["layout"]][1] += 1
            lang_counts[idx_row["language"]][1] += 1

            if not is_unstated_zero_discount:
                doc_exp_app += 1
                explicit_applicable += 1

            if status == "correct":
                doc_correct += 1
                total_correct += 1
                field_counts[metric_field][0] += 1
                type_counts[idx_row["document_type"]][0] += 1
                layout_counts[idx_row["layout"]][0] += 1
                lang_counts[idx_row["language"]][0] += 1
                if not is_unstated_zero_discount:
                    doc_exp_correct += 1
                    explicit_correct += 1
            elif status == "incorrect":
                doc_incorrect += 1
                pattern_docs["semantic_value_disagreement"].add(doc_id)
                pattern_occurrences["semantic_value_disagreement"] += 1
                issues.append(
                    {
                        "kind": "incorrect_field",
                        "field": metric_field,
                        "predicted": s["predicted"],
                        "expected": s["expected"],
                    }
                )
            elif status == "missing":
                doc_missing += 1
                if is_unstated_zero_discount:
                    doc_unstated_disc += 1
                    pattern_docs["unstated_discount_placeholder"].add(doc_id)
                    pattern_occurrences["unstated_discount_placeholder"] += 1
                else:
                    pattern_docs["missing_explicit_field"].add(doc_id)
                    pattern_occurrences["missing_explicit_field"] += 1
                    issues.append(
                        {
                            "kind": "missing_explicit_field",
                            "field": metric_field,
                            "expected": s["expected"],
                        }
                    )

        doc_records.append(
            DocumentEvalRecord(
                doc_id=doc_id,
                family_id=idx_row["family_id"],
                document_type=idx_row["document_type"],
                language=idx_row["language"],
                layout=idx_row["layout"],
                parse_passed=parse_ok,
                strict_conversion_passed=strict_ok,
                quotes_found=q_found,
                quotes_total=q_total,
                all_quotes_found=all_q,
                correct_fields=doc_correct,
                applicable_fields=doc_app,
                explicit_correct_fields=doc_exp_correct,
                explicit_applicable_fields=doc_exp_app,
                incorrect_fields=doc_incorrect,
                missing_fields=doc_missing,
                unstated_zero_discount_count=doc_unstated_disc,
                input_tokens=in_tok,
                output_tokens=out_tok,
                estimated_cost_usd=cost,
                elapsed_seconds=elapsed,
                issues=tuple(issues),
            )
        )

    pattern_Catalog = [
        (
            "unstated_discount_placeholder",
            "Unstated narrative/amendment discount returned as null vs. answer-key 0 placeholder",
            "Expected conservative behavior: keep null -> needs_review rather than assuming 0%.",
        ),
        (
            "cross_cell_or_missing_quote",
            "Extracted quote spans table header + cell or does not match contiguous PDF text",
            "Prompt guidance to quote only cell value text (e.g. 'None'), not column header + cell.",
        ),
        (
            "semantic_value_disagreement",
            "Verbatim PDF quote exists, but extracted field misinterprets clause meaning",
            "Enforce token/window context checks (e.g. term_context.py rejecting 'por unidad / mes' as billing cadence).",
        ),
        (
            "missing_explicit_field",
            "Explicitly evidenced contract field returned as null",
            "Add targeted field-completeness checks and route incomplete extractions to review.",
        ),
        (
            "parse_or_schema_failure",
            "Malformed JSON, max_tokens truncation, or schema validation rejection",
            "Route failed responses directly to manual review without silent retries.",
        ),
    ]
    patterns = tuple(
        FailurePattern(
            pattern_id=pid,
            title=title,
            count=pattern_occurrences[pid],
            affected_documents=tuple(sorted(pattern_docs[pid])),
            proposed_fix=fix,
        )
        for pid, title, fix in pattern_Catalog
        if pattern_occurrences[pid] > 0
    )

    mean_elapsed = (
        round(sum(elapsed_vals) / len(elapsed_vals), 3)
        if elapsed_vals
        else None
    )

    return BatchExtractionSummary(
        model=model,
        prompt_revision=prompt_revision,
        prompt_version=prompt_version,
        documents_evaluated=len(doc_records),
        parse_passed_count=sum(1 for r in doc_records if r.parse_passed),
        all_quotes_verified_count=sum(
            1 for r in doc_records if r.all_quotes_found
        ),
        strict_conversion_passed_count=sum(
            1 for r in doc_records if r.strict_conversion_passed
        ),
        overall_accuracy=wilson_interval(total_correct, total_applicable),
        explicit_field_accuracy=wilson_interval(
            explicit_correct, explicit_applicable
        ),
        by_field={
            k: wilson_interval(v[0], v[1]) for k, v in sorted(field_counts.items())
        },
        by_document_type={
            k: wilson_interval(v[0], v[1]) for k, v in sorted(type_counts.items())
        },
        by_layout={
            k: wilson_interval(v[0], v[1]) for k, v in sorted(layout_counts.items())
        },
        by_language={
            k: wilson_interval(v[0], v[1]) for k, v in sorted(lang_counts.items())
        },
        total_input_tokens=total_in_tok,
        total_output_tokens=total_out_tok,
        total_estimated_cost_usd=total_cost,
        mean_elapsed_seconds=mean_elapsed,
        elapsed_recorded_count=len(elapsed_vals),
        failure_patterns=patterns,
        document_records=tuple(doc_records),
    )


def compare_prompt_versions(
    summary_a: BatchExtractionSummary,
    summary_b: BatchExtractionSummary,
) -> dict:
    """Compare Prompt A and Prompt B on paired documents extracted under both."""
    rec_a = {r.doc_id: r for r in summary_a.document_records}
    rec_b = {r.doc_id: r for r in summary_b.document_records}
    paired_ids = sorted(set(rec_a) & set(rec_b))

    def _paired_stats(records_map: dict[str, DocumentEvalRecord]) -> dict:
        if not paired_ids:
            return {
                "documents": 0,
                "parse_passed": 0,
                "all_quotes_verified": 0,
                "overall_accuracy": wilson_interval(0, 0),
                "explicit_field_accuracy": wilson_interval(0, 0),
                "mean_input_tokens": 0.0,
                "mean_output_tokens": 0.0,
                "total_cost_usd": Decimal("0.0000"),
                "mean_elapsed_seconds": None,
            }
        rows = [records_map[d] for d in paired_ids]
        corr = sum(r.correct_fields for r in rows)
        app = sum(r.applicable_fields for r in rows)
        ecorr = sum(r.explicit_correct_fields for r in rows)
        eapp = sum(r.explicit_applicable_fields for r in rows)
        el = [r.elapsed_seconds for r in rows if r.elapsed_seconds is not None]
        return {
            "documents": len(rows),
            "parse_passed": sum(1 for r in rows if r.parse_passed),
            "all_quotes_verified": sum(1 for r in rows if r.all_quotes_found),
            "overall_accuracy": wilson_interval(corr, app),
            "explicit_field_accuracy": wilson_interval(ecorr, eapp),
            "mean_input_tokens": round(
                sum(r.input_tokens for r in rows) / len(rows), 1
            ),
            "mean_output_tokens": round(
                sum(r.output_tokens for r in rows) / len(rows), 1
            ),
            "total_cost_usd": sum(
                (r.estimated_cost_usd for r in rows), Decimal("0.0000")
            ),
            "mean_elapsed_seconds": (
                round(sum(el) / len(el), 3) if el else None
            ),
        }

    return {
        "paired_document_ids": tuple(paired_ids),
        "version_A": _paired_stats(rec_a),
        "version_B": _paired_stats(rec_b),
    }


def _error_matches_report(
    err: dict,
    report: FamilyValidationReport,
    include_review: bool,
) -> bool:
    allowed = {"mismatch", "needs_review"} if include_review else {"mismatch"}
    etype = err["error_type"]
    sku = err["sku"]

    if etype == "credit_not_applied":
        return any(
            f.kind == "credit"
            and f.field in ("coverage", "amount")
            and f.status in allowed
            for f in report.one_time_findings
        )

    expected_fields = {
        "quantity_mismatch": {"quantity"},
        "price_mismatch": {"unit_price"},
        "frequency_mismatch": {"billing_frequency"},
        "discount_missing": {"discount_percent"},
        "discount_end_mismatch": {"discount_end_date", "discount_percent"},
        "start_date_mismatch": {"coverage"},
        "termination_not_reflected": {"coverage"},
        "amendment_not_reflected": {"quantity", "unit_price", "coverage"},
    }.get(etype, {err["field"]})

    if include_review and (
        expected_fields & set(report.skipped_recurring_fields)
    ):
        return True

    return any(
        f.sku == sku and f.field in expected_fields and f.status in allowed
        for f in report.recurring_findings
    )


def evaluate_end_to_end_vs_truth(
    data_dir: str | Path = "data",
    results_dir: str | Path = "results/extractions",
    model: str = "claude-sonnet-4-6",
    prompt_revision: str = PROMPT_REVISION,
    prompt_version: str = "A",
    family_ids: list[str] | tuple[str, ...] | None = None,
) -> EndToEndComparison:
    """Compare billing validation on True Terms vs. AI-Extracted Terms."""
    data_path = Path(data_dir)
    with (data_path / "documents_index.csv").open(newline="", encoding="utf-8") as fh:
        docs_by_family = defaultdict(list)
        for r in csv.DictReader(fh):
            docs_by_family[r["family_id"]].append(r)

    with (data_path / "expected_terms.csv").open(newline="", encoding="utf-8") as fh:
        true_terms_by_fam = defaultdict(list)
        for r in csv.DictReader(fh):
            true_terms_by_fam[r["family_id"]].append(r)

    with (data_path / "expected_schedule.csv").open(newline="", encoding="utf-8") as fh:
        true_sched_by_fam = defaultdict(list)
        for r in csv.DictReader(fh):
            true_sched_by_fam[r["family_id"]].append(r)

    with (data_path / "billing_setup.csv").open(newline="", encoding="utf-8") as fh:
        setup_rows = list(csv.DictReader(fh))
    setup_by_fam = defaultdict(list)
    for r in setup_rows:
        setup_by_fam[r["family_id"]].append(r)

    with (data_path / "billing_one_time_items.csv").open(
        newline="", encoding="utf-8"
    ) as fh:
        ot_rows = list(csv.DictReader(fh))
    ot_by_fam = defaultdict(list)
    for r in ot_rows:
        ot_by_fam[r["family_id"]].append(r)

    with (data_path / "planted_errors.csv").open(newline="", encoding="utf-8") as fh:
        errors_by_fam = defaultdict(list)
        for r in csv.DictReader(fh):
            errors_by_fam[r["family_id"]].append(r)

    saved_by_doc = load_saved_by_doc(
        results_dir=results_dir,
        model=model,
        prompt_revision=prompt_revision,
        prompt_version=prompt_version,
    )

    if family_ids is None:
        # Select families where all family documents have a saved extraction.
        selected_families = tuple(
            sorted(
                fid
                for fid, drows in docs_by_family.items()
                if all(d["doc_id"] in saved_by_doc for d in drows)
            )
        )
    else:
        selected_families = tuple(sorted(family_ids))

    true_charge_totals: dict[str, Decimal] = {}
    true_cadence_totals: dict[str, Decimal] = {}
    true_mismatch_keys: set[tuple] = set()
    true_ot_mismatch_keys: set[tuple] = set()
    all_planted: list[dict] = []

    for fid in selected_families:
        all_planted.extend(errors_by_fam[fid])
        t_rows = true_terms_by_fam[fid]
        s_rows = setup_by_fam[fid]
        rec_findings = compare_billing_setup(
            t_rows, s_rows, fields=ALL_RECURRING_FIELDS
        )
        rec_exp = estimate_recurring_exposures(rec_findings, t_rows, s_rows)
        for f in rec_findings:
            if f.status == "mismatch":
                true_mismatch_keys.add((fid, f.sku, f.start_date, f.end_date, f.field))

        ot_findings = compare_one_time_items(
            true_sched_by_fam[fid], ot_by_fam[fid]
        )
        true_ot_extracted_like = [
            {
                "family_id": fid,
                "kind": r["charge_type"],
                "description": r["description"],
                "amount": str(abs(Decimal(r["amount"]))),
                "currency": r["currency"],
            }
            for r in true_sched_by_fam[fid]
            if r["charge_type"] in ("fee", "credit")
        ]
        ot_exp = estimate_one_time_exposures(
            ot_findings, true_ot_extracted_like, ot_by_fam[fid]
        )
        for f in ot_findings:
            if f.status == "mismatch":
                true_ot_mismatch_keys.add((fid, f.kind, f.description, f.field))

        fam_true_summary: FamilyExposureSummary = summarize_family_exposure(
            rec_findings, rec_exp, ot_findings, ot_exp
        )
        for curr, val in fam_true_summary.charge_exposure_by_currency.items():
            true_charge_totals[curr] = true_charge_totals.get(curr, ZERO) + val
        for curr, val in fam_true_summary.cadence_exposure_by_currency.items():
            true_cadence_totals[curr] = true_cadence_totals.get(curr, ZERO) + val

    blocked_families: dict[str, str] = {}
    reports_by_fam: dict[str, FamilyValidationReport] = {}

    for fid in selected_families:
        drows = docs_by_family[fid]
        doc_ids = [d["doc_id"] for d in drows]
        try:
            extractions = {
                d["doc_id"]: parse_saved_extraction(saved_by_doc[d["doc_id"]])
                for d in drows
            }
            pages = {
                d["doc_id"]: read_pdf_pages(data_path / d["file"])
                for d in drows
            }
            reports_by_fam[fid] = validate_family_extractions(
                family_id=fid,
                document_ids=doc_ids,
                extractions_by_doc=extractions,
                pages_by_doc=pages,
                configured_recurring_rows=setup_rows,
                configured_one_time_rows=ot_rows,
                require_verified_evidence=True,
            )
        except Exception as exc:
            blocked_families[fid] = f"{type(exc).__name__}: {exc}"

    # --- Mode 1: Without human review (auto-flagged mismatches only) ---
    caught_no_review: list[str] = []
    missed_no_review: list[str] = []
    for err in all_planted:
        fid = err["family_id"]
        rep = reports_by_fam.get(fid)
        if rep is not None and _error_matches_report(
            err, rep, include_review=False
        ):
            caught_no_review.append(err["error_id"])
        else:
            missed_no_review.append(err["error_id"])

    false_alarms = 0
    ai_charge_totals: dict[str, Decimal] = {}
    families_needing_review = set(blocked_families)

    for fid, rep in reports_by_fam.items():
        if not rep.exposure_summary.is_complete:
            families_needing_review.add(fid)
        for curr, val in rep.exposure_summary.charge_exposure_by_currency.items():
            ai_charge_totals[curr] = ai_charge_totals.get(curr, ZERO) + val
        for f in rep.recurring_findings:
            if (
                f.status == "mismatch"
                and (fid, f.sku, f.start_date, f.end_date, f.field)
                not in true_mismatch_keys
            ):
                false_alarms += 1
        for f in rep.one_time_findings:
            if (
                f.status == "mismatch"
                and (fid, f.kind, f.description, f.field)
                not in true_ot_mismatch_keys
            ):
                false_alarms += 1

    unquantified_no_review: dict[str, Decimal] = {}
    for curr in sorted(set(true_charge_totals) | set(ai_charge_totals)):
        diff = true_charge_totals.get(curr, ZERO) - ai_charge_totals.get(
            curr, ZERO
        )
        if diff != ZERO:
            unquantified_no_review[curr] = diff

    # --- Mode 2: With human review on blocked families & needs_review items ---
    caught_with_review: list[str] = []
    missed_with_review: list[str] = []
    for err in all_planted:
        fid = err["family_id"]
        if fid in blocked_families:
            caught_with_review.append(err["error_id"])
            continue
        rep = reports_by_fam[fid]
        if _error_matches_report(err, rep, include_review=True):
            caught_with_review.append(err["error_id"])
        else:
            missed_with_review.append(err["error_id"])

    # When human review resolves blocked/needs_review families, true variance on
    # reviewed families is recovered; any unreviewed missed family variance remains.
    recovered_charge_totals = dict(ai_charge_totals)
    for fid in families_needing_review:
        t_rows = true_terms_by_fam[fid]
        s_rows = setup_by_fam[fid]
        rec_f = compare_billing_setup(t_rows, s_rows, fields=ALL_RECURRING_FIELDS)
        rec_e = estimate_recurring_exposures(rec_f, t_rows, s_rows)
        ot_f = compare_one_time_items(true_sched_by_fam[fid], ot_by_fam[fid])
        ot_like = [
            {
                "family_id": fid,
                "kind": r["charge_type"],
                "description": r["description"],
                "amount": str(abs(Decimal(r["amount"]))),
                "currency": r["currency"],
            }
            for r in true_sched_by_fam[fid]
            if r["charge_type"] in ("fee", "credit")
        ]
        ot_e = estimate_one_time_exposures(ot_f, ot_like, ot_by_fam[fid])
        fam_true = summarize_family_exposure(rec_f, rec_e, ot_f, ot_e)
        rep = reports_by_fam.get(fid)
        already_counted = (
            rep.exposure_summary.charge_exposure_by_currency
            if rep is not None
            else {}
        )
        for curr, val in fam_true.charge_exposure_by_currency.items():
            recovered_charge_totals[curr] = (
                recovered_charge_totals.get(curr, ZERO)
                + val
                - already_counted.get(curr, ZERO)
            )

    unquantified_with_review: dict[str, Decimal] = {}
    for curr in sorted(set(true_charge_totals) | set(recovered_charge_totals)):
        diff = true_charge_totals.get(curr, ZERO) - recovered_charge_totals.get(
            curr, ZERO
        )
        if diff != ZERO:
            unquantified_with_review[curr] = diff

    return EndToEndComparison(
        evaluated_families=selected_families,
        blocked_families=blocked_families,
        true_planted_error_ids=tuple(e["error_id"] for e in all_planted),
        true_charge_exposure_by_currency=true_charge_totals,
        true_cadence_exposure_by_currency=true_cadence_totals,
        without_human_review=EndToEndModeMetrics(
            mode="without_human_review",
            planted_errors_total=len(all_planted),
            planted_errors_caught=len(caught_no_review),
            missed_errors=tuple(missed_no_review),
            false_alarm_count=false_alarms,
            families_sent_to_review=0,
            quantified_charge_exposure_by_currency=ai_charge_totals,
            unquantified_or_missed_charge_exposure_by_currency=unquantified_no_review,
        ),
        with_human_review=EndToEndModeMetrics(
            mode="with_human_review",
            planted_errors_total=len(all_planted),
            planted_errors_caught=len(caught_with_review),
            missed_errors=tuple(missed_with_review),
            false_alarm_count=false_alarms,
            families_sent_to_review=len(families_needing_review),
            quantified_charge_exposure_by_currency=recovered_charge_totals,
            unquantified_or_missed_charge_exposure_by_currency=unquantified_with_review,
        ),
    )
