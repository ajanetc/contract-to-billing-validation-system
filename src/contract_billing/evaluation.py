"""Day 4 evaluation: accuracy ranges, Prompt A vs. B, failure patterns, and E2E comparison.

Uses answer_key.json, expected_terms.csv, expected_schedule.csv, and planted_errors.csv
strictly as scoring benchmarks—never as inputs to extraction or detection.
"""

from __future__ import annotations

import csv
import json
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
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
from .billing.schedule import TermWindow
from .evaluate_extraction import HEADER_FIELDS, score_header_fields
from .pdf_reader import read_pdf_pages
from .prompts import PROMPT_REVISION
from .record_evaluation import score_line_items, score_one_time_charges
from .review_extraction import review_saved_extraction
from .schemas import BillingFrequency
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
    missing_record_count: int = 0
    unexpected_record_count: int = 0
    ambiguous_record_count: int = 0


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
    missing_record_count: int = 0
    unexpected_record_count: int = 0
    ambiguous_record_count: int = 0


@dataclass(frozen=True)
class EndToEndModeMetrics:
    """Results for one evaluation mode.

    Every planted error lands in exactly one of four buckets:
    detected_cause_identified, detected_cause_unidentified,
    routed_to_review_not_detected, or missed_errors.

    ``planted_errors_caught`` counts only detected_cause_identified errors.
    ``false_alarm_count`` and ``review_finding_count`` count findings.
    """

    mode: Literal_Mode  # "automatic" | "simulated_perfect_review"
    planted_errors_total: int
    planted_errors_caught: int
    missed_errors: tuple[str, ...]
    false_alarm_count: int
    families_sent_to_review: int
    quantified_charge_exposure_by_currency: dict[str, Decimal]
    unquantified_or_missed_charge_exposure_by_currency: dict[str, Decimal]
    detected_cause_identified: tuple[str, ...] = ()
    detected_cause_unidentified: tuple[str, ...] = ()
    routed_to_review_not_detected: tuple[str, ...] = ()
    review_finding_count: int = 0
    gross_family_exposure_gap_by_currency: dict[str, Decimal] = field(
        default_factory=dict
    )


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
    # error_id -> (automatic bucket, simulated-perfect-review bucket)
    error_attribution: dict[str, tuple[str, str]] = field(default_factory=dict)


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


DEFAULT_RESULTS_DIR = "results/extractions"


def _is_default_results_dir(results_dir: str | Path | None) -> bool:
    if results_dir is None:
        return True
    return Path(results_dir) == Path(DEFAULT_RESULTS_DIR)


def load_saved_by_doc(
    results_dir: str | Path | None = DEFAULT_RESULTS_DIR,
    model: str = "claude-sonnet-4-6",
    prompt_revision: str = PROMPT_REVISION,
    prompt_version: str = "A",
    data_dir: str | Path = "data",
) -> dict[str, dict]:
    """Load saved extraction responses keyed by ``document_id``.

    Checks ``results_dir`` first when present. When ``results_dir`` is ``None`` or
    left at the default ``results/extractions`` (which is gitignored on fresh
    clones), merges any missing documents from the committed portable snapshot
    ``data/saved_extractions_prompt_{a,b}.json``. Explicit custom ``results_dir``
    paths remain strictly isolated for unit and fixture tests.
    """
    by_doc: dict[str, dict] = {}
    if results_dir is not None and Path(results_dir).is_dir():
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

    if _is_default_results_dir(results_dir):
        snapshot_name = f"saved_extractions_prompt_{prompt_version.lower()}.json"
        snapshot_path = Path(data_dir) / snapshot_name
        if snapshot_path.is_file():
            bundle = json.loads(snapshot_path.read_text(encoding="utf-8"))
            snapshot_seen: set[str] = set()
            for payload in bundle.get("documents", []):
                if (
                    payload.get("model") == model
                    and payload.get("prompt_revision") == prompt_revision
                    and payload.get("prompt_version") == prompt_version
                ):
                    doc_id = payload["document_id"]
                    if doc_id in snapshot_seen:
                        raise ValueError(
                            f"Duplicate saved responses in snapshot for {doc_id}"
                        )
                    snapshot_seen.add(doc_id)
                    by_doc.setdefault(doc_id, payload)

    return by_doc


def evaluate_saved_extractions(
    data_dir: str | Path = "data",
    results_dir: str | Path | None = DEFAULT_RESULTS_DIR,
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
        data_dir=data_path,
    )

    field_counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    type_counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    layout_counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    lang_counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])

    total_correct = 0
    total_applicable = 0
    explicit_correct = 0
    explicit_applicable = 0
    total_missing_rec = 0
    total_unexpected_rec = 0
    total_ambiguous_rec = 0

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

        sku_to_ak_idx = {
            item["sku"]: idx
            for idx, item in enumerate(exp_fields["line_items"])
        }

        issues: list[dict] = []
        if not parse_ok:
            pattern_docs["parse_or_schema_failure"].add(doc_id)
            pattern_occurrences["parse_or_schema_failure"] += 1
            issues.append(
                {"kind": "parse_failure", "detail": review["parse_error"]}
            )
            unparsed_hdr = [
                {
                    "field": f,
                    "expected": exp_fields[f],
                    "status": "not_applicable" if exp_fields[f] is None else "missing",
                }
                for f in HEADER_FIELDS
            ]
            unparsed_li = score_line_items([], exp_fields["line_items"])
            unparsed_ot = score_one_time_charges([], exp_fields["one_time_charges"])
            unparsed_tagged = (
                [("header", s["field"], s) for s in unparsed_hdr]
                + [("line_item", f"line_items.{s['field']}", s) for s in unparsed_li["field_scores"]]
                + [("one_time", f"one_time_charges.{s['field']}", s) for s in unparsed_ot["field_scores"]]
            )
            doc_app = 0
            doc_exp_app = 0
            doc_missing = 0
            doc_unstated_disc = 0
            for section, metric_field, s in unparsed_tagged:
                if s["status"] == "not_applicable":
                    continue
                is_unstated_zero = (
                    section == "line_item"
                    and s["field"] == "discount_percent"
                    and str(s["expected"]) in ("0", "0.00")
                    and sku_to_ak_idx.get(s["record"]) is not None
                    and f"line_items[{sku_to_ak_idx[s['record']]}].discount_percent"
                    not in ak_evidence_fields
                )
                doc_app += 1
                total_applicable += 1
                doc_missing += 1
                field_counts[metric_field][1] += 1
                type_counts[idx_row["document_type"]][1] += 1
                layout_counts[idx_row["layout"]][1] += 1
                lang_counts[idx_row["language"]][1] += 1
                if not is_unstated_zero:
                    doc_exp_app += 1
                    explicit_applicable += 1
                else:
                    doc_unstated_disc += 1

            doc_missing_rec = len(unparsed_li["missing_records"]) + len(
                unparsed_ot["missing_records"]
            )
            total_missing_rec += doc_missing_rec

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
                    applicable_fields=doc_app,
                    explicit_correct_fields=0,
                    explicit_applicable_fields=doc_exp_app,
                    incorrect_fields=0,
                    missing_fields=doc_missing,
                    unstated_zero_discount_count=doc_unstated_disc,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    estimated_cost_usd=cost,
                    elapsed_seconds=elapsed,
                    issues=tuple(issues),
                    missing_record_count=doc_missing_rec,
                    unexpected_record_count=0,
                    ambiguous_record_count=0,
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

        doc_missing_rec = len(li_result["missing_records"]) + len(
            ot_result["missing_records"]
        )
        doc_unexpected_rec = len(li_result["unexpected_records"]) + len(
            ot_result["unexpected_records"]
        )
        doc_ambiguous_rec = len(li_result["ambiguous_records"]) + len(
            ot_result["ambiguous_records"]
        )
        total_missing_rec += doc_missing_rec
        total_unexpected_rec += doc_unexpected_rec
        total_ambiguous_rec += doc_ambiguous_rec

        for section_name, res in (("line_items", li_result), ("one_time_charges", ot_result)):
            for rec_label in res["unexpected_records"]:
                pattern_docs["unexpected_or_hallucinated_record"].add(doc_id)
                pattern_occurrences["unexpected_or_hallucinated_record"] += 1
                issues.append(
                    {
                        "kind": "unexpected_record",
                        "section": section_name,
                        "record": rec_label,
                    }
                )
            for rec_label in res["ambiguous_records"]:
                pattern_docs["ambiguous_duplicate_record"].add(doc_id)
                pattern_occurrences["ambiguous_duplicate_record"] += 1
                issues.append(
                    {
                        "kind": "ambiguous_record",
                        "section": section_name,
                        "record": rec_label,
                    }
                )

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
                and (status == "missing" or s.get("predicted") == "<ambiguous>")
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
                if is_unstated_zero_discount:
                    doc_unstated_disc += 1
                    pattern_docs["unstated_discount_placeholder"].add(doc_id)
                    pattern_occurrences["unstated_discount_placeholder"] += 1
                elif s.get("predicted") != "<ambiguous>":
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
                missing_record_count=doc_missing_rec,
                unexpected_record_count=doc_unexpected_rec,
                ambiguous_record_count=doc_ambiguous_rec,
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
            "unexpected_or_hallucinated_record",
            "Extracted SKU or one-time charge absent from the contract answer key",
            "Require verified SKU/charge quotes and flag unexpected line items for manual review.",
        ),
        (
            "ambiguous_duplicate_record",
            "Duplicate SKU or duplicate one-time charge key extracted from a single document",
            "Reject duplicate line identifiers during validation and route the document to review.",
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
        missing_record_count=total_missing_rec,
        unexpected_record_count=total_unexpected_rec,
        ambiguous_record_count=total_ambiguous_rec,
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
                "missing_records": 0,
                "unexpected_records": 0,
                "ambiguous_records": 0,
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
            "missing_records": sum(r.missing_record_count for r in rows),
            "unexpected_records": sum(r.unexpected_record_count for r in rows),
            "ambiguous_records": sum(r.ambiguous_record_count for r in rows),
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


def _family_needs_actionable_review(rep: FamilyValidationReport) -> bool:
    """Return True when a validated family has an actionable ambiguity requiring human review.

    Excludes benign informational markers:
    - Unstated narrative/amendment discount_percent (None) when configured setup is 0%.
    - Matched one-time items lacking a structured charge_date in the extraction schema.
    """
    if rep.skipped_recurring_fields:
        return True

    # Any confirmed mismatch whose dollar variance could not be quantified
    # (e.g., due to an unstated narrative discount on the affected segment)
    # requires human review to establish exposure.
    for f, exp in zip(rep.recurring_findings, rep.recurring_exposures):
        if f.status == "mismatch" and exp.basis == "unknown":
            return True
    for ot_f, ot_exp in zip(rep.one_time_findings, rep.one_time_exposures):
        if ot_f.status == "mismatch" and ot_exp.basis == "unknown":
            return True

    for row in rep.recurring_rows:
        disc = row.get("discount_percent")
        if disc not in (None, "", 0, Decimal("0")) and Decimal(str(disc)) > 0:
            if row.get("discount_end_date") in (None, ""):
                return True

    unscheduled_ranges = [
        (u.sku, u.period_start, u.period_end)
        for u in rep.expected_schedule.unscheduled_segments
    ]

    for f in rep.recurring_findings:
        if f.status != "needs_review":
            continue
        if f.field == "billing_frequency":
            # If schedule_adapter scheduled and reconciled this segment, frequency was checked.
            overlaps_unscheduled = any(
                sku == f.sku and p_start <= f.end_date and f.start_date <= p_end
                for sku, p_start, p_end in unscheduled_ranges
            )
            if not overlaps_unscheduled:
                continue
            return True
        if f.field not in ("discount_percent", "discount_end_date"):
            return True
        if f.field == "discount_percent" and f.actual not in (
            Decimal("0"),
            0,
            None,
        ):
            return True
        if f.field == "discount_end_date" and f.actual is not None:
            return True

    for ot_f in rep.one_time_findings:
        if ot_f.status == "needs_review" and ot_f.field != "charge_date":
            return True

    return False


# ---------------------------------------------------------------------------
# End-to-end evaluation: attribution rules
#
# Reference data (planted_errors.csv, billing_setup.csv target rows,
# expected_terms.csv, expected_schedule.csv) is used here only to SCORE
# pipeline findings. It never feeds the detection path.
# ---------------------------------------------------------------------------

DETECTED_CAUSE_IDENTIFIED = "detected_cause_identified"
DETECTED_CAUSE_UNIDENTIFIED = "detected_cause_unidentified"
ROUTED_TO_REVIEW = "routed_to_review_not_detected"
MISSED = "missed"

MODE_AUTOMATIC = "automatic"
MODE_SIMULATED_REVIEW = "simulated_perfect_review"

_RECURRING_FIELDS_BY_ERROR_TYPE: dict[str, frozenset[str]] = {
    "quantity_mismatch": frozenset({"quantity"}),
    "price_mismatch": frozenset({"unit_price"}),
    "frequency_mismatch": frozenset({"billing_frequency"}),
    "discount_missing": frozenset({"discount_percent"}),
    # A wrong discount end date also shows up as a discount_percent mismatch
    # in the segment between the two end dates.
    "discount_end_mismatch": frozenset({"discount_end_date", "discount_percent"}),
    "start_date_mismatch": frozenset({"coverage"}),
    "termination_not_reflected": frozenset({"coverage"}),
}


@dataclass(frozen=True)
class ErrorWindow:
    """The SKU and date range a planted recurring error affects."""

    sku: str
    start: date
    end: date


def _try_date(raw: object) -> date | None:
    if raw in (None, ""):
        return None
    try:
        return date.fromisoformat(str(raw).strip())
    except ValueError:
        return None


def _overlaps(a_start: date, a_end: date, b_start: date, b_end: date) -> bool:
    return a_start <= b_end and b_start <= a_end


def recurring_fields_for_error(err: dict) -> frozenset[str]:
    """Finding fields that identify the cause of a planted recurring error."""
    if err["error_type"] == "amendment_not_reflected":
        return frozenset({err["field"], "coverage"})
    return _RECURRING_FIELDS_BY_ERROR_TYPE.get(
        err["error_type"], frozenset({err["field"]})
    )


def error_window(err: dict, setup_by_id: dict[str, dict]) -> ErrorWindow:
    """Locate a planted recurring error using its target setup row.

    The window is the target row's period, widened to include any date in
    the planted expected/configured values (for example, a correct start
    date that falls before the configured start).
    """
    target = err["target_id"]
    row = setup_by_id.get(target)
    if row is None:
        raise ValueError(
            f"Planted error {err['error_id']} targets unknown setup row {target}"
        )
    if row["family_id"] != err["family_id"] or row["sku"] != err["sku"]:
        raise ValueError(
            f"Planted error {err['error_id']} does not agree with setup row {target}"
        )
    dates = [
        d
        for d in (
            _try_date(row["start_date"]),
            _try_date(row["end_date"]),
            _try_date(err.get("expected")),
            _try_date(err.get("configured")),
        )
        if d is not None
    ]
    if not dates:
        raise ValueError(f"Setup row {target} has no usable dates")
    return ErrorWindow(sku=row["sku"], start=min(dates), end=max(dates))


def classify_planted_error(
    err: dict,
    report: FamilyValidationReport | None,
    *,
    include_review: bool,
    setup_by_id: dict[str, dict],
    family_routed_to_review: bool = False,
) -> str:
    """Put one planted error into exactly one attribution bucket.

    ``report`` is None when the family was blocked by the evidence/parse gate.
    """
    if report is None:
        return ROUTED_TO_REVIEW

    allowed = {"mismatch", "needs_review"} if include_review else {"mismatch"}

    if err["error_type"] == "credit_not_applied":
        bucket = _classify_credit_error(err, report, allowed)
    else:
        bucket = _classify_recurring_error(err, report, allowed, setup_by_id)

    if bucket == MISSED and family_routed_to_review:
        return ROUTED_TO_REVIEW
    return bucket


def _classify_credit_error(
    err: dict, report: FamilyValidationReport, allowed: set[str]
) -> str:
    """Match on kind and amount (planted target items are absent from setup)."""
    target_amount = abs(Decimal(err["expected"]))
    amount_unknown_candidate = False
    for f, exp in zip(report.one_time_findings, report.one_time_exposures):
        if f.kind != "credit" or f.status not in allowed:
            continue
        if f.field not in ("coverage", "amount"):
            continue
        if f.field == "coverage" and f.expected == "missing":
            # An extra configured credit is not evidence of a missing one.
            continue
        if exp.expected_amount is None:
            amount_unknown_candidate = True
            continue
        if abs(exp.expected_amount) == target_amount:
            return DETECTED_CAUSE_IDENTIFIED
    return DETECTED_CAUSE_UNIDENTIFIED if amount_unknown_candidate else MISSED


def _classify_recurring_error(
    err: dict,
    report: FamilyValidationReport,
    allowed: set[str],
    setup_by_id: dict[str, dict],
) -> str:
    window = error_window(err, setup_by_id)
    fields = recurring_fields_for_error(err)

    for f in report.recurring_findings:
        if (
            f.status in allowed
            and f.sku == window.sku
            and f.field in fields
            and _overlaps(f.start_date, f.end_date, window.start, window.end)
        ):
            return DETECTED_CAUSE_IDENTIFIED

    for sf in report.schedule_findings:
        if (
            sf.status in allowed
            and sf.sku == window.sku
            and _overlaps(sf.period_start, sf.period_end, window.start, window.end)
        ):
            return DETECTED_CAUSE_UNIDENTIFIED

    if fields & set(report.skipped_recurring_fields):
        # The pipeline declared this field unchecked: routed, not detected.
        return ROUTED_TO_REVIEW

    return MISSED


def _one_time_signature(exp) -> tuple | None:
    if exp.expected_amount is None or exp.actual_amount is None:
        return None
    return (abs(exp.expected_amount), abs(exp.actual_amount))


def count_false_alarms(
    report: FamilyValidationReport,
    planted_errors: list[dict],
    setup_by_id: dict[str, dict],
    true_recurring_mismatches: list,
    true_one_time_mismatches: list[tuple],
) -> int:
    """Count mismatch findings explained by neither a planted error nor a
    reference mismatch. Unit: findings. Uses the same overlap rules as
    detection credit.
    """
    recurring_errs = [
        (e, error_window(e, setup_by_id), recurring_fields_for_error(e))
        for e in planted_errors
        if e["error_type"] != "credit_not_applied"
    ]
    credit_amounts = {
        abs(Decimal(e["expected"]))
        for e in planted_errors
        if e["error_type"] == "credit_not_applied"
    }

    false_alarms = 0

    for f in report.recurring_findings:
        if f.status != "mismatch":
            continue
        explained = any(
            f.sku == w.sku
            and f.field in fields
            and _overlaps(f.start_date, f.end_date, w.start, w.end)
            for _, w, fields in recurring_errs
        ) or any(
            f.sku == t.sku
            and f.field == t.field
            and _overlaps(f.start_date, f.end_date, t.start_date, t.end_date)
            for t in true_recurring_mismatches
        )
        if not explained:
            false_alarms += 1

    for sf in report.schedule_findings:
        if sf.status != "mismatch":
            continue
        explained = any(
            sf.sku == w.sku
            and _overlaps(sf.period_start, sf.period_end, w.start, w.end)
            for _, w, _ in recurring_errs
        ) or any(
            sf.sku == t.sku
            and _overlaps(sf.period_start, sf.period_end, t.start_date, t.end_date)
            for t in true_recurring_mismatches
        )
        if not explained:
            false_alarms += 1

    for f, exp in zip(report.one_time_findings, report.one_time_exposures):
        if f.status != "mismatch":
            continue
        if (
            f.kind == "credit"
            and exp.expected_amount is not None
            and abs(exp.expected_amount) in credit_amounts
        ):
            continue
        sig = _one_time_signature(exp)
        explained = False
        for tf, texp in true_one_time_mismatches:
            if tf.kind != f.kind or tf.field != f.field:
                continue
            tsig = _one_time_signature(texp)
            if sig is not None and tsig is not None:
                if sig == tsig:
                    explained = True
                    break
            elif tf.description == f.description:
                explained = True
                break
        if not explained:
            false_alarms += 1

    return false_alarms


def count_review_findings(report: FamilyValidationReport) -> int:
    """Reviewer workload: needs_review findings of every kind."""
    return (
        sum(1 for f in report.recurring_findings if f.status == "needs_review")
        + sum(1 for f in report.one_time_findings if f.status == "needs_review")
        + sum(1 for f in report.schedule_findings if f.status == "needs_review")
    )


def _true_windows_for_family(
    fid: str, t_rows: list[dict], sched_rows: list[dict]
) -> tuple[TermWindow, ...]:
    by_doc: dict[str, list[dict]] = defaultdict(list)
    for r in sched_rows:
        if r["charge_type"] == "recurring":
            by_doc[r["term_document"]].append(r)

    windows: list[TermWindow] = []
    for term_doc, doc_rows in by_doc.items():
        w_start = min(date.fromisoformat(r["period_start"]) for r in doc_rows)
        w_end = max(date.fromisoformat(r["period_end"]) for r in doc_rows)
        w_curr = doc_rows[0]["currency"]
        matching_term = next(
            (
                tr
                for tr in t_rows
                if date.fromisoformat(tr["start_date"]) <= w_end
                and date.fromisoformat(tr["end_date"]) >= w_start
            ),
            None,
        )
        if matching_term is None:
            continue
        windows.append(
            TermWindow(
                family_id=fid,
                term_document=term_doc,
                start=w_start,
                end=w_end,
                billing_frequency=BillingFrequency(
                    matching_term["billing_frequency"]
                ),
                currency=w_curr,
            )
        )
    windows.sort(key=lambda w: w.start)
    return tuple(windows)


def _true_one_time_like(fid: str, sched_rows: list[dict]) -> list[dict]:
    return [
        {
            "family_id": fid,
            "kind": r["charge_type"],
            "description": r["description"],
            "amount": str(abs(Decimal(r["amount"]))),
            "currency": r["currency"],
        }
        for r in sched_rows
        if r["charge_type"] in ("fee", "credit")
    ]


def _add_into(totals: dict[str, Decimal], values: dict[str, Decimal]) -> None:
    for curr, val in values.items():
        totals[curr] = totals.get(curr, ZERO) + val


def _net_gap(
    true_totals: dict[str, Decimal], found_totals: dict[str, Decimal]
) -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    for curr in sorted(set(true_totals) | set(found_totals)):
        diff = true_totals.get(curr, ZERO) - found_totals.get(curr, ZERO)
        if diff != ZERO:
            out[curr] = diff
    return out


def _gross_family_gap(
    true_by_fam: dict[str, dict[str, Decimal]],
    found_by_fam: dict[str, dict[str, Decimal]],
) -> dict[str, Decimal]:
    """Sum of per-family absolute gaps, so families cannot offset each other."""
    out: dict[str, Decimal] = {}
    for fid in sorted(set(true_by_fam) | set(found_by_fam)):
        t = true_by_fam.get(fid, {})
        a = found_by_fam.get(fid, {})
        for curr in set(t) | set(a):
            diff = abs(t.get(curr, ZERO) - a.get(curr, ZERO))
            if diff != ZERO:
                out[curr] = out.get(curr, ZERO) + diff
    return dict(sorted(out.items()))


def evaluate_end_to_end_vs_truth(
    data_dir: str | Path = "data",
    results_dir: str | Path | None = DEFAULT_RESULTS_DIR,
    model: str = "claude-sonnet-4-6",
    prompt_revision: str = PROMPT_REVISION,
    prompt_version: str = "A",
    family_ids: list[str] | tuple[str, ...] | None = None,
) -> EndToEndComparison:
    """Score the saved-extraction pipeline against benchmark reference data.

    Two modes:
    - automatic: only ``mismatch`` findings count as detections.
    - simulated_perfect_review: ``needs_review`` findings also count. Exposure
      for families sent to review is recovered from REFERENCE data, i.e. it
      models a perfect reviewer. It is not measured human performance.

    Blocked families (evidence or parse gate) are "routed to review", never
    "caught". Any other exception stops the evaluation.
    """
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
    setup_by_id = {r["setup_id"]: r for r in setup_rows}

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
        data_dir=data_path,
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
        unknown = [fid for fid in selected_families if fid not in docs_by_family]
        if unknown:
            raise ValueError(f"Unknown family IDs: {unknown}")
        missing = [
            d["doc_id"]
            for fid in selected_families
            for d in docs_by_family[fid]
            if d["doc_id"] not in saved_by_doc
        ]
        if missing:
            raise ValueError(
                f"Selected families lack saved extractions for: {missing}"
            )

    # --- Reference ("true") side, used only for scoring ---
    true_charge_totals: dict[str, Decimal] = {}
    true_cadence_totals: dict[str, Decimal] = {}
    true_charge_by_fam: dict[str, dict[str, Decimal]] = {}
    true_rec_mismatches_by_fam: dict[str, list] = {}
    true_ot_mismatches_by_fam: dict[str, list[tuple]] = {}
    all_planted: list[dict] = []

    for fid in selected_families:
        all_planted.extend(errors_by_fam[fid])
        t_rows = true_terms_by_fam[fid]
        s_rows = setup_by_fam[fid]
        true_windows = _true_windows_for_family(
            fid, t_rows, true_sched_by_fam[fid]
        )
        rec_findings = compare_billing_setup(
            t_rows, s_rows, fields=ALL_RECURRING_FIELDS
        )
        rec_exp = estimate_recurring_exposures(
            rec_findings, t_rows, s_rows, reference_windows=true_windows
        )
        true_rec_mismatches_by_fam[fid] = [
            f for f in rec_findings if f.status == "mismatch"
        ]

        ot_findings = compare_one_time_items(true_sched_by_fam[fid], ot_by_fam[fid])
        ot_exp = estimate_one_time_exposures(
            ot_findings,
            _true_one_time_like(fid, true_sched_by_fam[fid]),
            ot_by_fam[fid],
        )
        true_ot_mismatches_by_fam[fid] = [
            (f, e) for f, e in zip(ot_findings, ot_exp) if f.status == "mismatch"
        ]

        fam_true_summary: FamilyExposureSummary = summarize_family_exposure(
            rec_findings, rec_exp, ot_findings, ot_exp
        )
        true_charge_by_fam[fid] = dict(fam_true_summary.charge_exposure_by_currency)
        _add_into(true_charge_totals, fam_true_summary.charge_exposure_by_currency)
        _add_into(true_cadence_totals, fam_true_summary.cadence_exposure_by_currency)

    # --- Pipeline side: saved extractions -> validation ---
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
        except ValueError as exc:
            blocked_families[fid] = f"Parse gate: {type(exc).__name__}: {exc}"
            continue
        pages = {d["doc_id"]: read_pdf_pages(data_path / d["file"]) for d in drows}
        rep = validate_family_extractions(
            family_id=fid,
            document_ids=doc_ids,
            extractions_by_doc=extractions,
            pages_by_doc=pages,
            configured_recurring_rows=setup_rows,
            configured_one_time_rows=ot_rows,
            require_verified_evidence=True,
        )
        if rep.status in ("blocked_evidence", "customer_mismatch"):
            blocked_families[fid] = rep.status_reason
        elif rep.status in ("evaluated", "missing_setup"):
            reports_by_fam[fid] = rep
        else:
            raise ValueError(
                f"Unexpected family validation status for {fid}: {rep.status!r}"
            )

    false_alarms = 0
    review_findings = 0
    ai_charge_totals: dict[str, Decimal] = {}
    ai_charge_by_fam: dict[str, dict[str, Decimal]] = {}
    families_needing_review = set(blocked_families)

    for fid, rep in reports_by_fam.items():
        if _family_needs_actionable_review(rep):
            families_needing_review.add(fid)
        fam_ai = dict(rep.exposure_summary.charge_exposure_by_currency)
        ai_charge_by_fam[fid] = fam_ai
        _add_into(ai_charge_totals, fam_ai)
        false_alarms += count_false_alarms(
            rep,
            errors_by_fam[fid],
            setup_by_id,
            true_rec_mismatches_by_fam[fid],
            true_ot_mismatches_by_fam[fid],
        )
        review_findings += count_review_findings(rep)

    # --- Attribution, both modes ---
    buckets_auto: dict[str, list[str]] = defaultdict(list)
    buckets_review: dict[str, list[str]] = defaultdict(list)
    error_attribution: dict[str, tuple[str, str]] = {}
    for err in all_planted:
        fid = err["family_id"]
        rep = reports_by_fam.get(fid)
        auto = classify_planted_error(
            err, rep, include_review=False, setup_by_id=setup_by_id
        )
        review = classify_planted_error(
            err,
            rep,
            include_review=True,
            setup_by_id=setup_by_id,
            family_routed_to_review=fid in families_needing_review,
        )
        buckets_auto[auto].append(err["error_id"])
        buckets_review[review].append(err["error_id"])
        error_attribution[err["error_id"]] = (auto, review)

    # Simulated perfect review: reviewed families recover their REFERENCE exposure.
    recovered_charge_by_fam = dict(ai_charge_by_fam)
    for fid in families_needing_review:
        recovered_charge_by_fam[fid] = dict(true_charge_by_fam.get(fid, {}))
    recovered_charge_totals: dict[str, Decimal] = {}
    for vals in recovered_charge_by_fam.values():
        _add_into(recovered_charge_totals, vals)

    def _metrics(mode, buckets, sent, quantified, quantified_by_fam):
        return EndToEndModeMetrics(
            mode=mode,
            planted_errors_total=len(all_planted),
            planted_errors_caught=len(buckets[DETECTED_CAUSE_IDENTIFIED]),
            missed_errors=tuple(buckets[MISSED]),
            false_alarm_count=false_alarms,
            families_sent_to_review=sent,
            quantified_charge_exposure_by_currency=quantified,
            unquantified_or_missed_charge_exposure_by_currency=_net_gap(
                true_charge_totals, quantified
            ),
            detected_cause_identified=tuple(buckets[DETECTED_CAUSE_IDENTIFIED]),
            detected_cause_unidentified=tuple(buckets[DETECTED_CAUSE_UNIDENTIFIED]),
            routed_to_review_not_detected=tuple(buckets[ROUTED_TO_REVIEW]),
            review_finding_count=review_findings,
            gross_family_exposure_gap_by_currency=_gross_family_gap(
                true_charge_by_fam, quantified_by_fam
            ),
        )

    return EndToEndComparison(
        evaluated_families=selected_families,
        blocked_families=blocked_families,
        true_planted_error_ids=tuple(e["error_id"] for e in all_planted),
        true_charge_exposure_by_currency=true_charge_totals,
        true_cadence_exposure_by_currency=true_cadence_totals,
        without_human_review=_metrics(
            MODE_AUTOMATIC, buckets_auto, 0, ai_charge_totals, ai_charge_by_fam
        ),
        with_human_review=_metrics(
            MODE_SIMULATED_REVIEW,
            buckets_review,
            len(families_needing_review),
            recovered_charge_totals,
            recovered_charge_by_fam,
        ),
        error_attribution=error_attribution,
    )