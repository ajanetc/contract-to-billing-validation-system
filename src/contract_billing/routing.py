"""Experimental review-routing models: rule-based baseline vs. logistic regression.

IMPORTANT: Feature extraction uses ONLY observable signals from the PDF and AI
extraction response. The answer key is used strictly to compute evaluation labels
(y_true), never as a model input feature. Presented as an experiment, not a
production model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import GroupKFold
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from .billing.term_context import extract_billing_context
from .check_evidence import check_document_evidence
from .discount_dates import derive_discount_end_date
from .evaluate_extraction import score_header_fields
from .extraction_records import extraction_to_record
from .record_evaluation import score_line_items, score_one_time_charges
from .validate_extraction import parse_saved_extraction

FEATURE_NAMES: tuple[str, ...] = (
    "hard_flag_count",
    "parse_failed",
    "missing_quote_count",
    "unknown_discount_count",
    "positive_discount_missing_end_count",
    "unknown_context_count",
    "amendment_has_frequency",
    "has_relative_start",
    "line_item_count",
    "one_time_charge_count",
    "page_count",
    "is_spanish",
    "is_amendment",
    "is_renewal",
    "is_termination",
    "pdf_has_fine_print",
    "pdf_has_order_summary",
    "pdf_has_slash_date",
    "pdf_has_word_percent",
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
    rule_focused: RoutingMetrics
    rule_conservative: RoutingMetrics
    logistic_regression_cv: RoutingMetrics | None
    feature_weights: dict[str, float]
    note: str = ""


def extract_routing_features(
    doc_id: str,
    family_id: str,
    saved_result: dict,
    pages: list[dict],
) -> dict[str, int | float]:
    """Extract observable, non-cheating features from one PDF + AI response."""
    full_pdf_text = "\n".join(p.get("text", "") for p in pages)
    has_fine_print = int(
        bool(
            re.search(
                r"\b(?:Terms and Conditions|T[eé]rminos y Condiciones)\b",
                full_pdf_text,
                flags=re.IGNORECASE,
            )
        )
    )
    has_summary = int(
        bool(
            re.search(
                r"\b(?:Order Summary|Resumen del Pedido)\b",
                full_pdf_text,
                flags=re.IGNORECASE,
            )
        )
    )
    has_slash_date = int(bool(re.search(r"\b\d{2}/\d{2}/\d{4}\b", full_pdf_text)))
    has_word_pct = int(
        bool(
            re.search(
                r"\b(?:percent|por ciento)\b",
                full_pdf_text,
                flags=re.IGNORECASE,
            )
        )
    )

    try:
        extracted = parse_saved_extraction(saved_result)
    except Exception:
        return {
            "hard_flag_count": 3,
            "parse_failed": 1,
            "missing_quote_count": 0,
            "unknown_discount_count": 0,
            "positive_discount_missing_end_count": 0,
            "unknown_context_count": 2,
            "amendment_has_frequency": 0,
            "has_relative_start": 0,
            "line_item_count": 0,
            "one_time_charge_count": 0,
            "page_count": len(pages),
            "is_spanish": 0,
            "is_amendment": 0,
            "is_renewal": 0,
            "is_termination": 0,
            "pdf_has_fine_print": has_fine_print,
            "pdf_has_order_summary": has_summary,
            "pdf_has_slash_date": has_slash_date,
            "pdf_has_word_percent": has_word_pct,
        }

    checks = check_document_evidence(extracted, pages)
    missing_quotes = sum(1 for c in checks if not c["quote_found"])

    doc_type = extracted.document_type.value.value
    unknown_discounts = sum(
        1 for li in extracted.line_items if li.discount_percent is None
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
    hard_flags = (
        missing_quotes
        + pos_disc_missing_end
        + unknown_context
        + amendment_has_freq
    )

    return {
        "hard_flag_count": hard_flags,
        "parse_failed": 0,
        "missing_quote_count": missing_quotes,
        "unknown_discount_count": unknown_discounts,
        "positive_discount_missing_end_count": pos_disc_missing_end,
        "unknown_context_count": unknown_context,
        "amendment_has_frequency": amendment_has_freq,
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
        "pdf_has_fine_print": has_fine_print,
        "pdf_has_order_summary": has_summary,
        "pdf_has_slash_date": has_slash_date,
        "pdf_has_word_percent": has_word_pct,
    }


def compute_document_review_label(
    doc_id: str,
    family_id: str,
    saved_result: dict,
    pages: list[dict],
    answer_key_doc: dict,
) -> int:
    """Ground-truth scoring label (1 = extraction error, bad quote, or underived active discount).

    Used ONLY as y_true for evaluation/training, never as an input feature.
    """
    try:
        extracted = parse_saved_extraction(saved_result)
    except Exception:
        return 1

    checks = check_document_evidence(extracted, pages)
    if not checks or any(not c["quote_found"] for c in checks):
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

    # Also label 1 if a true positive discount cannot have its end date derived.
    doc_type = extracted.document_type.value.value
    if doc_type in ("order_form", "renewal") and extracted.service_start_date:
        record = extraction_to_record(
            extracted, document_id=doc_id, family_id=family_id
        )
        start_dt = extracted.service_start_date.value
        for idx, item in enumerate(extracted.line_items):
            if item.discount_percent is not None and item.discount_percent.value > 0:
                end_dt = derive_discount_end_date(
                    record, idx, start_dt, item.discount_percent.value
                )
                if end_dt.status != "derived":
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


def rule_predict_focused(feature_row: dict) -> int:
    """High-precision deterministic rule baseline."""
    return int(
        feature_row["parse_failed"] == 1
        or feature_row["missing_quote_count"] > 0
        or feature_row["positive_discount_missing_end_count"] > 0
        or feature_row["unknown_context_count"] > 0
        or feature_row["amendment_has_frequency"] == 1
    )


def rule_predict_conservative(feature_row: dict) -> int:
    """Conservative deterministic baseline (also reviews any unstated discount)."""
    return int(
        rule_predict_focused(feature_row) == 1
        or feature_row["unknown_discount_count"] > 0
    )


def run_routing_experiment(
    rows: list[dict],
    max_splits: int = 5,
    threshold: float = 0.5,
) -> RoutingExperimentResult:
    """Compare rule baselines vs. family-grouped cross-validated logistic regression.

    Each element in `rows` must contain `doc_id`, `family_id`, `y_true`, and
    all `FEATURE_NAMES`.
    """
    if not rows:
        raise ValueError("At least one row is required for routing evaluation")

    df = pd.DataFrame(rows)
    y_true = df["y_true"].astype(int).tolist()
    groups = df["family_id"].tolist()
    unique_families = sorted(set(groups))
    pos_families = {
        fam for fam, yt in zip(groups, y_true) if yt == 1
    }
    neg_families = {
        fam for fam in unique_families if fam not in pos_families
    }

    pred_focused = [rule_predict_focused(r) for r in rows]
    pred_conserv = [rule_predict_conservative(r) for r in rows]

    m_focused = compute_routing_metrics(
        "rule_focused_baseline", y_true, pred_focused
    )
    m_conserv = compute_routing_metrics(
        "rule_conservative_baseline", y_true, pred_conserv
    )

    X = df[list(FEATURE_NAMES)].astype(float)

    # Family-grouped CV requires at least 2 positive families and 2 negative families
    # so every training fold sees both classes.
    max_valid_folds = min(
        max_splits,
        len(unique_families),
        len(pos_families),
        len(neg_families),
    )

    if max_valid_folds < 2:
        return RoutingExperimentResult(
            n_documents=len(rows),
            n_families=len(unique_families),
            n_positive_documents=sum(y_true),
            n_folds=0,
            rule_focused=m_focused,
            rule_conservative=m_conserv,
            logistic_regression_cv=None,
            feature_weights={},
            note=(
                f"Insufficient class diversity across families for GroupKFold CV "
                f"(positive families={len(pos_families)}, "
                f"negative families={len(neg_families)}; need >=2 of each)."
            ),
        )

    gkf = GroupKFold(n_splits=max_valid_folds)
    oof_preds = [0] * len(rows)

    for train_idx, test_idx in gkf.split(X, y_true, groups=groups):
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
        y_train = [y_true[i] for i in train_idx]
        model.fit(X.iloc[train_idx], y_train)
        probs = model.predict_proba(X.iloc[test_idx])[:, 1]
        for idx_pos, prob in zip(test_idx, probs):
            oof_preds[idx_pos] = int(prob >= threshold)

    full_model = Pipeline(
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
    full_model.fit(X, y_true)
    coefs = full_model.named_steps["clf"].coef_[0]
    weights = {
        feat: round(float(w), 4)
        for feat, w in sorted(
            zip(FEATURE_NAMES, coefs), key=lambda kv: abs(kv[1]), reverse=True
        )
    }

    m_logreg = compute_routing_metrics(
        f"logistic_regression_{max_valid_folds}fold_group_cv",
        y_true,
        oof_preds,
    )

    return RoutingExperimentResult(
        n_documents=len(rows),
        n_families=len(unique_families),
        n_positive_documents=sum(y_true),
        n_folds=max_valid_folds,
        rule_focused=m_focused,
        rule_conservative=m_conserv,
        logistic_regression_cv=m_logreg,
        feature_weights=weights,
        note=(
            "Experimental out-of-fold evaluation grouped by family_id "
            "(synthetic benchmark; not a production claim)."
        ),
    )
