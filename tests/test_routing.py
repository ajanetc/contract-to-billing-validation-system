"""Unit tests for experimental review-routing baselines and GroupKFold logistic regression."""

from __future__ import annotations

import copy
import inspect
import json
import re
from pathlib import Path

import pytest

from contract_billing.pdf_reader import read_pdf_pages
from contract_billing.routing import (
    DOMAIN_RULE_SIGNAL_NAMES,
    FEATURE_NAMES,
    ML_FEATURE_NAMES,
    PRE_GATE_SIGNAL_NAMES,
    compute_document_review_label,
    compute_routing_metrics,
    extract_routing_features,
    rule_predict_domain_invariants,
    rule_predict_quote_and_null,
    run_routing_experiment,
)

FIXTURES_DIR = Path("tests/fixtures/extractions")


def _unpack_response_json(saved: dict) -> dict:
    text = saved["response"]["content"][0]["text"].strip()
    m = re.fullmatch(
        r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```[ \t]*",
        text,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if m:
        text = m.group(1)
    return json.loads(text)


def test_compute_routing_metrics_hand_worked_example():
    # 10 documents: 4 true errors (indices 0..3), 6 clean (indices 4..9).
    # Router flags indices 0, 1, 2 (3 TP) and index 4 (1 FP); misses index 3 (1 FN); leaves 5..9 (5 TN).
    # Precision = 3 / 4 = 0.7500
    # Recall (% errors caught) = 3 / 4 = 0.7500
    # F1 = 0.7500
    # % sent to review = 4 / 10 = 0.4000
    y_true = [1, 1, 1, 1, 0, 0, 0, 0, 0, 0]
    y_pred = [1, 1, 1, 0, 1, 0, 0, 0, 0, 0]

    m = compute_routing_metrics("hand_worked", y_true, y_pred)
    assert (m.tp, m.fp, m.tn, m.fn) == (3, 1, 5, 1)
    assert m.total_documents == 10
    assert m.total_positive_errors == 4
    assert m.precision == 0.7500
    assert m.recall == 0.7500
    assert m.f1 == 0.7500
    assert m.share_sent_to_review == 0.4000
    assert m.share_of_errors_caught == 0.7500

    with pytest.raises(ValueError, match="non-empty and equal length"):
        compute_routing_metrics("bad", [1], [1, 0])


def test_feature_extractor_never_accepts_answer_key_and_separates_ml_from_domain_signals():
    sig = inspect.signature(extract_routing_features)
    assert "answer_key" not in sig.parameters
    assert "answer_key_doc" not in sig.parameters
    assert set(ML_FEATURE_NAMES).isdisjoint(DOMAIN_RULE_SIGNAL_NAMES)
    assert set(ML_FEATURE_NAMES).isdisjoint(PRE_GATE_SIGNAL_NAMES)
    assert "parse_failed" not in ML_FEATURE_NAMES
    assert not any(f.startswith("pdf_has_") for f in FEATURE_NAMES)

    ak = json.loads(Path("data/answer_key.json").read_text(encoding="utf-8"))
    ak_by_doc = {d["doc_id"]: d for d in ak["documents"]}

    # 1. Clean order form (OF-2025-0003) -> domain rule does NOT send to review; label == 0.
    of3 = json.loads((FIXTURES_DIR / "OF-2025-0003.json").read_text(encoding="utf-8"))
    of3_pages = read_pdf_pages("data/documents/OF-2025-0003.pdf")
    feats_of3 = extract_routing_features("OF-2025-0003", "F003", of3, of3_pages)
    assert tuple(feats_of3.keys()) == FEATURE_NAMES
    assert rule_predict_domain_invariants(feats_of3) == 0
    assert (
        compute_document_review_label(
            "OF-2025-0003", "F003", of3, of3_pages, ak_by_doc["OF-2025-0003"]
        )
        == 0
    )

    # 1b. Non-circularity check: corrupt ONLY a quote while keeping all extracted field
    #     values accurate against answer_key.json -> guardrail flags review (1), but y_true stays 0!
    quote_only_of3 = copy.deepcopy(of3)
    q_payload = _unpack_response_json(quote_only_of3)
    q_payload["line_items"][0]["unit_price"]["quote"] = "Header\nCell Mismatch"
    quote_only_of3["response"]["content"][0]["text"] = json.dumps(q_payload)
    feats_q_only = extract_routing_features(
        "OF-2025-0003", "F003", quote_only_of3, of3_pages
    )
    assert feats_q_only["missing_quote_count"] == 1
    assert rule_predict_domain_invariants(feats_q_only) == 1
    assert (
        compute_document_review_label(
            "OF-2025-0003",
            "F003",
            quote_only_of3,
            of3_pages,
            ak_by_doc["OF-2025-0003"],
        )
        == 0
    )

    # 2. Clean amendment with unstated 0% discount (AMD-0003-01):
    #    - Domain rule = 0, Quote+null rule = 1 (unknown_discount_count > 0), y_true label = 0.
    amd3 = json.loads((FIXTURES_DIR / "AMD-0003-01.json").read_text(encoding="utf-8"))
    amd3_pages = read_pdf_pages("data/documents/AMD-0003-01.pdf")
    feats_amd3 = extract_routing_features("AMD-0003-01", "F003", amd3, amd3_pages)
    assert rule_predict_domain_invariants(feats_amd3) == 0
    assert rule_predict_quote_and_null(feats_amd3) == 1
    assert (
        compute_document_review_label(
            "AMD-0003-01", "F003", amd3, amd3_pages, ak_by_doc["AMD-0003-01"]
        )
        == 0
    )

    # 3. Amendment hallucinating billing_frequency (mirrors real AMD-0005-01 failure mode) -> flagged!
    hallucinated_amd = copy.deepcopy(amd3)
    payload = _unpack_response_json(hallucinated_amd)
    payload["billing_frequency"] = {
        "value": "monthly",
        "quote": "per unit / month",
        "page": 1,
    }
    hallucinated_amd["response"]["content"][0]["text"] = json.dumps(payload)
    feats_halluc = extract_routing_features(
        "AMD-0003-01", "F003", hallucinated_amd, amd3_pages
    )
    assert feats_halluc["is_amendment"] == 1
    assert feats_halluc["extracted_has_frequency"] == 1
    assert feats_halluc["amendment_has_frequency"] == 1
    assert rule_predict_domain_invariants(feats_halluc) == 1
    assert (
        compute_document_review_label(
            "AMD-0003-01",
            "F003",
            hallucinated_amd,
            amd3_pages,
            ak_by_doc["AMD-0003-01"],
        )
        == 1
    )

    # 4. Unparseable JSON -> parse_failed == 1, flagged by both rules, label == 1.
    broken = copy.deepcopy(of3)
    broken["response"]["content"][0]["text"] = "not json"
    feats_broken = extract_routing_features("OF-2025-0003", "F003", broken, of3_pages)
    assert feats_broken["parse_failed"] == 1
    assert rule_predict_domain_invariants(feats_broken) == 1
    assert rule_predict_quote_and_null(feats_broken) == 1
    assert (
        compute_document_review_label(
            "OF-2025-0003", "F003", broken, of3_pages, ak_by_doc["OF-2025-0003"]
        )
        == 1
    )


def test_run_routing_experiment_stratified_group_kfold_pregate_and_fallback():
    base_clean = {f: 0 for f in FEATURE_NAMES}
    base_clean["line_item_count"] = 2
    base_clean["page_count"] = 1
    base_clean["output_tokens"] = 750

    rows = []
    # Build 10 synthetic families (20 docs): 4 families have observable errors, 6 are clean.
    for fam_idx in range(1, 11):
        fid = f"F{fam_idx:03d}"
        is_err_fam = fam_idx <= 4
        for doc_num in (1, 2):
            feat = dict(base_clean)
            y = 0
            if is_err_fam and doc_num == 1:
                feat["is_amendment"] = 1
                feat["extracted_has_frequency"] = 1
                feat["amendment_has_frequency"] = 1
                y = 1
            rows.append(
                {
                    "doc_id": f"{fid}-D{doc_num}",
                    "family_id": fid,
                    "y_true": y,
                    **feat,
                }
            )
    # Add one unparseable document to verify hard pre-gating outside LogisticRegression.
    unparsed_feat = dict(base_clean)
    unparsed_feat["parse_failed"] = 1
    rows.append(
        {
            "doc_id": "F011-D1",
            "family_id": "F011",
            "y_true": 1,
            **unparsed_feat,
        }
    )

    res = run_routing_experiment(rows, max_splits=4)
    assert res.n_documents == 21
    assert res.n_families == 11
    assert res.n_positive_documents == 5
    assert res.n_folds == 4
    assert res.rule_domain_invariants.recall == 1.0
    assert res.rule_domain_invariants.precision == 1.0
    assert res.logistic_regression_cv is not None
    assert res.logistic_regression_cv.recall >= 0.80
    assert set(res.feature_weights) == set(ML_FEATURE_NAMES)
    assert "parse_failed" not in res.feature_weights

    # Fallback when fewer than 2 positive parsed families exist:
    tiny_rows = [r for r in rows if r["family_id"] in ("F001", "F005", "F006")]
    tiny_res = run_routing_experiment(tiny_rows)
    assert tiny_res.n_folds == 0
    assert tiny_res.logistic_regression_cv is None
    assert "Insufficient class diversity" in tiny_res.note
