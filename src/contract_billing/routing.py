"""Experimental review-routing models: rule baselines vs. StratifiedGroupKFold logistic regression.

IMPORTANT:
- Feature extraction uses ONLY observable signals from the PDF and AI extraction response.
- Ground-truth labels (`y_true`) come strictly from `answer_key.json` value/record scoring
  (plus unparseable responses), never from downstream deterministic guardrails
  (`check_document_evidence` or `derive_discount_end_date`).
- The logistic regression model (`ML_FEATURE_NAMES`) is fit strictly on parsed documents
  (`parse_failed == 0`) without synthetic `render.py` template-header regexes.
- Presented as an experiment on synthetic data, not a production model.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import StratifiedGroupKFold
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from .billing.term_context import extract_billing_context
from .check_evidence import check_document_evidence
from .discount_dates import derive_discount_end_date
from .evaluate_extraction import score_header_fields
from .extraction_records import extraction_to_record
from .record_evaluation import score_line_items, score_one_time_charges
from .validate_extraction import parse_saved_extraction

# Hard pre-gate signal handled deterministically before ML fitting.
PRE_GATE_SIGNAL_NAMES: tuple[str, ...] = ("parse_failed",)

# Observable PDF + LLM extraction features fed to LogisticRegression (parsed docs only).
ML_FEATURE_NAMES: tuple[str, ...] = (
    "missing_quote_count",
    "unknown_discount_count",
    "positive_discount_no_months_count",
    "extracted_has_frequency",
    "has_relative_start",
    "line_item_count",
    "one_time_charge_count",
    "page_count",
    "is_spanish",
    "is_amendment",
    "is_renewal",
    "is_termination",
    "output_tokens",
)

# Additional deterministic domain-invariant signals used only by `rule_domain_invariants`.
DOMAIN_RULE_SIGNAL_NAMES: tuple[str, ...] = (
    "positive_discount_missing_end_count",
    "unknown_context_count",
    "amendment_has_frequency",
)

FEATURE_NAMES: tuple[str, ...] = (
    PRE_GATE_SIGNAL_NAMES + ML_FEATURE_NAMES + DOMAIN_RULE_SIGNAL_NAMES
)


@dataclass(frozen=True)
class RoutingMetrics:
    name: str
    total_documents: int
    total_positive_errors: int
    tp: int
    fp: int
    tn: int
    fn: int
    precision: float
    recall: float
    f1: float
    share_sent_to_review: float
    share_of_errors_caught: float


@dataclass(frozen=True)
class RoutingExperimentResult:
    n_documents: int
    n_families: int
    n_positive_documents: int
    n_folds: int
    rule_quote_and_null: RoutingMetrics
    rule_domain_invariants: RoutingMetrics
    logistic_regression_cv: RoutingMetrics | None
    feature_weights: dict[str, float]
    note: str = ""


def extract_routing_features(
    doc_id: str,
    family_id: str,
    saved_result: dict,
    pages: list[dict],
) -> dict[str, int | float]:
    """Extract observable, non-cheating signals from one PDF + AI response."""
    out_tokens = int(
        saved_result.get("response", {}).get("usage", {}).get("output_tokens")
        or 0
    )

    try:
        extracted = parse_saved_extraction(saved_result)
    except Exception:
        return {
            "parse_failed": 1,
            "missing_quote_count": 0,
            "unknown_discount_count": 0,
            "positive_discount_no_months_count": 0,
            "extracted_has_frequency": 0,
            "has_relative_start": 0,
            "line_item_count": 0,
            "one_time_charge_count": 0,
            "page_count": len(pages),
            "is_spanish": 0,
            "is_amendment": 0,
            "is_renewal": 0,
            "is_termination": 0,
            "output_tokens": out_tokens,
            "positive_discount_missing_end_count": 0,
            "unknown_context_count": 2,
            "amendment_has_frequency": 0,
        }

    checks = check_document_evidence(extracted, pages)
    missing_quotes = sum(1 for c in checks if not c["quote_found"])

    doc_type = extracted.document_type.value.value
    unknown_discounts = sum(
        1 for li in extracted.line_items if li.discount_percent is None
    )
    pos_disc_no_months = sum(
        1
        for li in extracted.line_items
        if li.discount_percent is not None
        and li.discount_percent.value > 0
        and li.discount_months is None
    )

    unknown_context = 0
    pos_disc_missing_end = 0
    try:
        record = extraction_to_record(
            extracted, document_id=doc_id, family_id=family_id
        )
        ctx = extract_billing_context(record)
        if ctx.currency.status != "explicit":
            unknown_context += 1
        if doc_type in ("order_form", "renewal") and (
            ctx.billing_frequency.status != "explicit"
        ):
            unknown_context += 1

        if doc_type in ("order_form", "renewal") and extracted.service_start_date:
            start_dt = extracted.service_start_date.value
            for idx, li in enumerate(extracted.line_items):
                if li.discount_percent is not None and li.discount_percent.value > 0:
                    derived = derive_discount_end_date(
                        record, idx, start_dt, li.discount_percent.value
                    )
                    if derived.status != "derived":
                        pos_disc_missing_end += 1
    except Exception:
        unknown_context += 2

    amendment_has_freq = int(
        doc_type == "amendment" and extracted.billing_frequency is not None
    )

    return {
        "parse_failed": 0,
        "missing_quote_count": missing_quotes,
        "unknown_discount_count": unknown_discounts,
        "positive_discount_no_months_count": pos_disc_no_months,
        "extracted_has_frequency": int(extracted.billing_frequency is not None),
        "has_relative_start": int(
            extracted.relative_service_start_days is not None
        ),
        "line_item_count": len(extracted.line_items),
        "one_time_charge_count": len(extracted.one_time_charges),
        "page_count": len(pages),
        "is_spanish": int(extracted.language.value == "es"),
        "is_amendment": int(doc_type == "amendment"),
        "is_renewal": int(doc_type == "renewal"),
        "is_termination": int(doc_type == "termination"),
        "output_tokens": out_tokens,
        "positive_discount_missing_end_count": pos_disc_missing_end,
        "unknown_context_count": unknown_context,
        "amendment_has_frequency": amendment_has_freq,
    }


def compute_document_review_label(
    doc_id: str,
    family_id: str,
    saved_result: dict,
    pages: list[dict] | None,
    answer_key_doc: dict,
) -> int:
    """Ground-truth scoring label (1 = value/record extraction error vs. answer_key.json, or unparseable).

    Used ONLY as y_true for evaluation/training, never as an input feature.
    Does NOT call check_document_evidence or derive_discount_end_date so guardrails
    never define their own ground truth. (`doc_id`, `family_id`, and `pages` are
    retained in the signature for caller compatibility.)
    """
    del doc_id, family_id, pages
    try:
        extracted = parse_saved_extraction(saved_result)
    except Exception:
        return 1

    exp_fields = answer_key_doc["fields"]
    ak_evidence_fields = {e["field"] for e in answer_key_doc["evidence"]}
    hdr = score_header_fields(extracted, exp_fields)
    li = score_line_items(extracted.line_items, exp_fields["line_items"])
    ot = score_one_time_charges(
        extracted.one_time_charges, exp_fields["one_time_charges"]
    )

    if li["missing_records"] or li["unexpected_records"] or li["ambiguous_records"]:
        return 1
    if ot["missing_records"] or ot["unexpected_records"] or ot["ambiguous_records"]:
        return 1

    sku_to_idx = {
        item["sku"]: idx for idx, item in enumerate(exp_fields["line_items"])
    }

    for s in hdr + ot["field_scores"]:
        if s["status"] in ("incorrect", "missing"):
            return 1

    for s in li["field_scores"]:
        if s["status"] == "incorrect":
            return 1
        if s["status"] == "missing":
            # Distinguish unstated narrative/amendment 0% placeholders from real omissions.
            ak_idx = sku_to_idx.get(s["record"])
            is_unstated_zero = (
                s["field"] == "discount_percent"
                and str(s["expected"]) in ("0", "0.00")
                and ak_idx is not None
                and f"line_items[{ak_idx}].discount_percent"
                not in ak_evidence_fields
            )
            if not is_unstated_zero:
                return 1

    return 0


def compute_routing_metrics(
    name: str,
    y_true: list[int] | tuple[int, ...],
    y_pred: list[int] | tuple[int, ...],
) -> RoutingMetrics:
    """Compute confusion matrix, precision, recall, F1, review rate, and catch rate."""
    if len(y_true) != len(y_pred) or not y_true:
        raise ValueError("y_true and y_pred must be non-empty and equal length")

    tp = sum(1 for yt, yp in zip(y_true, y_pred) if yt == 1 and yp == 1)
    fp = sum(1 for yt, yp in zip(y_true, y_pred) if yt == 0 and yp == 1)
    tn = sum(1 for yt, yp in zip(y_true, y_pred) if yt == 0 and yp == 0)
    fn = sum(1 for yt, yp in zip(y_true, y_pred) if yt == 1 and yp == 0)

    n = len(y_true)
    positives = tp + fn
    sent = tp + fp

    precision = tp / sent if sent > 0 else 0.0
    recall = tp / positives if positives > 0 else 0.0
    f1 = (
        2.0 * precision * recall / (precision + recall)
        if (precision + recall) > 0
        else 0.0
    )

    return RoutingMetrics(
        name=name,
        total_documents=n,
        total_positive_errors=positives,
        tp=tp,
        fp=fp,
        tn=tn,
        fn=fn,
        precision=round(precision, 4),
        recall=round(recall, 4),
        f1=round(f1, 4),
        share_sent_to_review=round(sent / n, 4),
        share_of_errors_caught=round(recall, 4),
    )


def rule_predict_quote_and_null(feature_row: dict) -> int:
    """Generic surface baseline: review on schema error, missing quote, or null discount."""
    return int(
        feature_row["parse_failed"] == 1
        or feature_row["missing_quote_count"] > 0
        or feature_row["unknown_discount_count"] > 0
    )


def rule_predict_domain_invariants(feature_row: dict) -> int:
    """Engineered domain baseline using Day 3 contract-accounting invariants."""
    return int(
        feature_row["parse_failed"] == 1
        or feature_row["missing_quote_count"] > 0
        or feature_row["positive_discount_missing_end_count"] > 0
        or feature_row["unknown_context_count"] > 0
        or feature_row["amendment_has_frequency"] == 1
    )


# Backward-compatible aliases
rule_predict_conservative = rule_predict_quote_and_null
rule_predict_focused = rule_predict_domain_invariants


def run_routing_experiment(
    rows: list[dict],
    max_splits: int = 5,
    threshold: float = 0.5,
) -> RoutingExperimentResult:
    """Compare rule baselines vs. stratified family-grouped CV logistic regression.

    Each element in `rows` must contain `doc_id`, `family_id`, `y_true`, and
    all `FEATURE_NAMES`. Unparseable documents (`parse_failed == 1`) are routed by a
    deterministic pre-gate; `LogisticRegression` is fit strictly on parsed rows using
    `ML_FEATURE_NAMES`.
    """
    if not rows:
        raise ValueError("At least one row is required for routing evaluation")

    df = pd.DataFrame(rows)
    y_true = df["y_true"].astype(int).tolist()
    groups = df["family_id"].tolist()
    unique_families = sorted(set(groups))

    pred_surface = [rule_predict_quote_and_null(r) for r in rows]
    pred_domain = [rule_predict_domain_invariants(r) for r in rows]

    m_surface = compute_routing_metrics(
        "rule_quote_and_null_baseline", y_true, pred_surface
    )
    m_domain = compute_routing_metrics(
        "rule_domain_invariants_in_sample", y_true, pred_domain
    )

    parsed_indices = [
        i for i, r in enumerate(rows) if int(r.get("parse_failed", 0)) == 0
    ]
    parsed_df = df.iloc[parsed_indices].reset_index(drop=True)
    y_parsed = parsed_df["y_true"].astype(int).tolist()
    groups_parsed = parsed_df["family_id"].tolist()
    unique_parsed_families = sorted(set(groups_parsed))
    pos_families = {
        fam for fam, yt in zip(groups_parsed, y_parsed) if yt == 1
    }
    neg_families = {
        fam for fam in unique_parsed_families if fam not in pos_families
    }

    max_valid_folds = min(
        max_splits,
        len(unique_parsed_families),
        len(pos_families),
        len(neg_families),
    )

    if max_valid_folds < 2:
        return RoutingExperimentResult(
            n_documents=len(rows),
            n_families=len(unique_families),
            n_positive_documents=sum(y_true),
            n_folds=0,
            rule_quote_and_null=m_surface,
            rule_domain_invariants=m_domain,
            logistic_regression_cv=None,
            feature_weights={},
            note=(
                f"Insufficient class diversity across parsed families for StratifiedGroupKFold CV "
                f"(positive families={len(pos_families)}, "
                f"negative families={len(neg_families)}; need >=2 of each)."
            ),
        )

    X_parsed = parsed_df[list(ML_FEATURE_NAMES)].astype(float)
    sgkf = StratifiedGroupKFold(n_splits=max_valid_folds)
    # Pre-gate: unparseable rows deterministically route to review (1).
    oof_preds = [1] * len(rows)
    fold_coefs: list[np.ndarray] = []

    for train_idx, test_idx in sgkf.split(
        X_parsed, y_parsed, groups=groups_parsed
    ):
        y_train = [y_parsed[i] for i in train_idx]
        if len(set(y_train)) < 2:
            return RoutingExperimentResult(
                n_documents=len(rows),
                n_families=len(unique_families),
                n_positive_documents=sum(y_true),
                n_folds=0,
                rule_quote_and_null=m_surface,
                rule_domain_invariants=m_domain,
                logistic_regression_cv=None,
                feature_weights={},
                note="StratifiedGroupKFold produced a single-class training fold; ML CV skipped.",
            )
        model = Pipeline(
            [
                ("scaler", StandardScaler()),
                (
                    "clf",
                    LogisticRegression(
                        class_weight="balanced",
                        C=1.0,
                        max_iter=1000,
                        random_state=20261121,
                    ),
                ),
            ]
        )
        model.fit(X_parsed.iloc[train_idx], y_train)
        fold_coefs.append(model.named_steps["clf"].coef_[0])
        probs = model.predict_proba(X_parsed.iloc[test_idx])[:, 1]
        for parsed_pos, prob in zip(test_idx, probs):
            oof_preds[parsed_indices[parsed_pos]] = int(prob >= threshold)

    mean_coefs = np.mean(fold_coefs, axis=0)
    weights = {
        feat: round(float(w), 4)
        for feat, w in sorted(
            zip(ML_FEATURE_NAMES, mean_coefs),
            key=lambda kv: abs(kv[1]),
            reverse=True,
        )
    }

    m_logreg = compute_routing_metrics(
        f"logistic_regression_{max_valid_folds}fold_stratified_group_cv",
        y_true,
        oof_preds,
    )

    return RoutingExperimentResult(
        n_documents=len(rows),
        n_families=len(unique_families),
        n_positive_documents=sum(y_true),
        n_folds=max_valid_folds,
        rule_quote_and_null=m_surface,
        rule_domain_invariants=m_domain,
        logistic_regression_cv=m_logreg,
        feature_weights=weights,
        note=(
            "Experimental out-of-fold StratifiedGroupKFold evaluation grouped by family_id "
            "on parsed documents against non-circular answer_key.json labels "
            "(synthetic benchmark; not a production claim)."
        ),
    )
