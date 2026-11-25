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
    FEATURE_NAMES,
    compute_document_review_label,
    compute_routing_metrics,
    extract_routing_features,
    rule_predict_conservative,
    rule_predict_focused,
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


def test_feature_extractor_never_accepts_answer_key_and_flags_observable_risks():
    sig = inspect.signature(extract_routing_features)
    assert "answer_key" not in sig.parameters
    assert "answer_key_doc" not in sig.parameters

    ak = json.loads(Path("data/answer_key.json").read_text(encoding="utf-8"))
    ak_by_doc = {d["doc_id"]: d for d in ak["documents"]}

    # 1. Clean order form (OF-2025-0003) -> focused rule does NOT send to review; label == 0.
    of3 = json.loads((FIXTURES_DIR / "OF-2025-0003.json").read_text(encoding="utf-8"))
    of3_pages = read_pdf_pages("data/documents/OF-2025-0003.pdf")
    feats_of3 = extract_routing_features("OF-2025-0003", "F003", of3, of3_pages)
    assert tuple(feats_of3.keys()) == FEATURE_NAMES
    assert feats_of3["hard_flag_count"] == 0
    assert rule_predict_focused(feats_of3) == 0
    assert (
        compute_document_review_label(
            "OF-2025-0003", "F003", of3, of3_pages, ak_by_doc["OF-2025-0003"]
        )
        == 0
    )

    # 2. Clean amendment with unstated 0% discount (AMD-0003-01):
    #    - Focused rule = 0, Conservative rule = 1 (unknown_discount_count > 0), y_true label = 0.
    amd3 = json.loads((FIXTURES_DIR / "AMD-0003-01.json").read_text(encoding="utf-8"))
    amd3_pages = read_pdf_pages("data/documents/AMD-0003-01.pdf")
    feats_amd3 = extract_routing_features("AMD-0003-01", "F003", amd3, amd3_pages)
    assert rule_predict_focused(feats_amd3) == 0
    assert rule_predict_conservative(feats_amd3) == 1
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
    assert feats_halluc["amendment_has_frequency"] == 1
    assert feats_halluc["hard_flag_count"] >= 1
    assert rule_predict_focused(feats_halluc) == 1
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

    # 4. Unparseable JSON -> parse_failed == 1, flagged by focused rule, label == 1.
    broken = copy.deepcopy(of3)
    broken["response"]["content"][0]["text"] = "not json"
    feats_broken = extract_routing_features("OF-2025-0003", "F003", broken, of3_pages)
    assert feats_broken["parse_failed"] == 1
    assert feats_broken["hard_flag_count"] >= 1
    assert rule_predict_focused(feats_broken) == 1
    assert (
        compute_document_review_label(
            "OF-2025-0003", "F003", broken, of3_pages, ak_by_doc["OF-2025-0003"]
        )
        == 1
    )


def test_run_routing_experiment_group_kfold_and_small_sample_fallback():
    base_clean = {f: 0 for f in FEATURE_NAMES}
    base_clean["line_item_count"] = 2
    base_clean["page_count"] = 1

    rows = []
    # Build 10 synthetic families (20 docs): 4 families have observable errors, 6 are clean.
    for fam_idx in range(1, 11):
        fid = f"F{fam_idx:03d}"
        is_err_fam = fam_idx <= 4
        for doc_num in (1, 2):
            feat = dict(base_clean)
            y = 0
            if is_err_fam and doc_num == 1:
                feat["missing_quote_count"] = 1
                feat["positive_discount_missing_end_count"] = (
                    1 if fam_idx % 2 == 0 else 0
                )
                feat["hard_flag_count"] = (
                    feat["missing_quote_count"]
                    + feat["positive_discount_missing_end_count"]
                )
                y = 1
            rows.append(
                {
                    "doc_id": f"{fid}-D{doc_num}",
                    "family_id": fid,
                    "y_true": y,
                    **feat,
                }
            )

    res = run_routing_experiment(rows, max_splits=4)
    assert res.n_documents == 20
    assert res.n_families == 10
    assert res.n_positive_documents == 4
    assert res.n_folds == 4
    assert res.rule_focused.recall == 1.0
    assert res.rule_focused.precision == 1.0
    assert res.logistic_regression_cv is not None
    assert res.logistic_regression_cv.recall >= 0.75
    assert set(res.feature_weights) == set(FEATURE_NAMES)

    # Fallback when fewer than 2 positive families exist:
    tiny_rows = [r for r in rows if r["family_id"] in ("F001", "F005", "F006")]
    tiny_res = run_routing_experiment(tiny_rows)
    assert tiny_res.n_folds == 0
    assert tiny_res.logistic_regression_cv is None
    assert "Insufficient class diversity" in tiny_res.note
