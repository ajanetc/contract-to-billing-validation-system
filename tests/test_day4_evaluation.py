"""Unit and integration tests for Day 4 extraction evaluation, E2E comparison, and batch CLI."""

from __future__ import annotations

import copy
import json
import re
from decimal import Decimal
from pathlib import Path

import pytest

from contract_billing import evaluation as evaluation_mod
from contract_billing.evaluation import (
    compare_prompt_versions,
    estimate_call_cost_usd,
    evaluate_end_to_end_vs_truth,
    evaluate_saved_extractions,
    wilson_interval,
)
from scripts import evaluate_day4, evaluate_saved, run_batch_extraction

FIXTURES_DIR = Path("tests/fixtures/extractions")
FIXTURE_MODEL = "claude-sonnet-4-6"
FIXTURE_REVISION = "relative-and-discount-v2"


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


def test_wilson_interval_hand_worked_math():
    # Hand-worked check: 80/100 at z = 1.96
    # p = 0.80, z^2 = 3.8416, denom = 1.038416
    # center = (0.80 + 0.019208) / 1.038416 = 0.78890156...
    # half_width = 1.96 * sqrt((0.16 + 0.009604) / 100) / 1.038416 = 0.0777389...
    # low = 0.7112, high = 0.8666
    iv = wilson_interval(80, 100)
    assert iv.correct == 80
    assert iv.total == 100
    assert iv.accuracy == 0.8000
    assert iv.ci_low == 0.7112
    assert iv.ci_high == 0.8666

    empty = wilson_interval(0, 0)
    assert (empty.accuracy, empty.ci_low, empty.ci_high) == (0.0, 0.0, 0.0)

    perfect = wilson_interval(10, 10)
    assert perfect.accuracy == 1.0
    assert perfect.ci_high == 1.0
    assert 0.72 <= perfect.ci_low < 1.0

    with pytest.raises(ValueError, match="Invalid counts"):
        wilson_interval(5, 4)


def test_estimate_call_cost_usd_hand_worked():
    # 2,000 input tokens @ $3/MTok ($0.0060) + 800 output tokens @ $15/MTok ($0.0120) = $0.0180
    assert estimate_call_cost_usd(2000, 800) == Decimal("0.0180")


def test_evaluate_saved_extractions_on_committed_fixtures():
    summary = evaluate_saved_extractions(
        data_dir="data",
        results_dir=FIXTURES_DIR,
        model=FIXTURE_MODEL,
        prompt_revision=FIXTURE_REVISION,
        prompt_version="A",
    )

    assert summary.documents_evaluated == 5
    assert summary.parse_passed_count == 5
    assert summary.all_quotes_verified_count == 5
    # Narrative order forms OF-2025-0003 and OF-2025-0008 have null unstated discounts,
    # so single-doc strict conversion passes on 3/5 while family reconstruction handles all 5.
    assert summary.strict_conversion_passed_count == 3

    # Every explicitly evidenced contract field across the 5 fixtures matches ground truth.
    assert summary.explicit_field_accuracy.accuracy == 1.0
    assert set(summary.by_language) == {"en", "es"}
    assert set(summary.by_document_type) == {"order_form", "amendment", "renewal"}
    assert "line_items.unit_price" in summary.by_field

    # Narrative/amendment docs leave unstated discount_percent as null while answer_key has 0.
    pattern_ids = {p.pattern_id for p in summary.failure_patterns}
    assert "unstated_discount_placeholder" in pattern_ids
    assert "parse_or_schema_failure" not in pattern_ids
    assert "semantic_value_disagreement" not in pattern_ids


def test_evaluate_saved_extractions_detects_quote_semantic_and_parse_failures(tmp_path):
    of3 = json.loads((FIXTURES_DIR / "OF-2025-0003.json").read_text(encoding="utf-8"))
    amd3 = json.loads((FIXTURES_DIR / "AMD-0003-01.json").read_text(encoding="utf-8"))
    of5 = json.loads((FIXTURES_DIR / "OF-2025-0005.json").read_text(encoding="utf-8"))

    # 1. Corrupt OF-2025-0003 with a non-existent quote + wrong quantity.
    bad_of3 = copy.deepcopy(of3)
    payload_of3 = _unpack_response_json(bad_of3)
    payload_of3["line_items"][0]["quantity"]["value"] = 999
    payload_of3["line_items"][0]["quantity"]["quote"] = "Nonexistent Header\n999"
    bad_of3["response"]["content"][0]["text"] = json.dumps(payload_of3)
    bad_of3["elapsed_seconds"] = 4.2
    (tmp_path / "OF-2025-0003.json").write_text(json.dumps(bad_of3), encoding="utf-8")

    # 2. Corrupt AMD-0003-01 with unparseable JSON.
    bad_amd3 = copy.deepcopy(amd3)
    bad_amd3["response"]["content"][0]["text"] = "{broken json"
    bad_amd3["elapsed_seconds"] = 1.8
    (tmp_path / "AMD-0003-01.json").write_text(json.dumps(bad_amd3), encoding="utf-8")

    # 3. Keep OF-2025-0005 valid with elapsed_seconds.
    good_of5 = copy.deepcopy(of5)
    good_of5["elapsed_seconds"] = 6.0
    (tmp_path / "OF-2025-0005.json").write_text(json.dumps(good_of5), encoding="utf-8")

    summary = evaluate_saved_extractions(
        data_dir="data",
        results_dir=tmp_path,
        model=FIXTURE_MODEL,
        prompt_revision=FIXTURE_REVISION,
        prompt_version="A",
    )

    assert summary.documents_evaluated == 3
    assert summary.parse_passed_count == 2
    assert summary.all_quotes_verified_count == 1
    assert summary.elapsed_recorded_count == 3
    assert summary.mean_elapsed_seconds == 4.0

    # Parse-failed AMD-0003-01 still anchors its ground-truth fields in the denominator.
    rec_by_id = {r.doc_id: r for r in summary.document_records}
    assert rec_by_id["AMD-0003-01"].applicable_fields > 0
    assert rec_by_id["AMD-0003-01"].explicit_applicable_fields > 0
    assert rec_by_id["AMD-0003-01"].missing_record_count == 2

    pattern_ids = {p.pattern_id for p in summary.failure_patterns}
    assert "parse_or_schema_failure" in pattern_ids
    assert "cross_cell_or_missing_quote" in pattern_ids
    assert "semantic_value_disagreement" in pattern_ids


def test_evaluate_saved_extractions_tracks_unexpected_and_ambiguous_records_with_fixed_denominator(
    tmp_path,
):
    of3 = json.loads((FIXTURES_DIR / "OF-2025-0003.json").read_text(encoding="utf-8"))

    clean_dir = tmp_path / "clean"
    clean_dir.mkdir()
    (clean_dir / "OF-2025-0003.json").write_text(json.dumps(of3), encoding="utf-8")
    clean_sum = evaluate_saved_extractions(
        data_dir="data",
        results_dir=clean_dir,
        model=FIXTURE_MODEL,
        prompt_revision=FIXTURE_REVISION,
        prompt_version="A",
    )
    clean_rec = clean_sum.document_records[0]

    # Duplicate existing SKU and inject a hallucinated extra SKU.
    noisy_of3 = copy.deepcopy(of3)
    payload = _unpack_response_json(noisy_of3)
    dup_line = copy.deepcopy(payload["line_items"][0])
    fake_line = copy.deepcopy(payload["line_items"][0])
    fake_line["sku"] = {"value": "FAKE-SKU", "quote": "Order Form", "page": 1}
    payload["line_items"].extend([dup_line, fake_line])
    noisy_of3["response"]["content"][0]["text"] = json.dumps(payload)

    noisy_dir = tmp_path / "noisy"
    noisy_dir.mkdir()
    (noisy_dir / "OF-2025-0003.json").write_text(
        json.dumps(noisy_of3), encoding="utf-8"
    )
    noisy_sum = evaluate_saved_extractions(
        data_dir="data",
        results_dir=noisy_dir,
        model=FIXTURE_MODEL,
        prompt_revision=FIXTURE_REVISION,
        prompt_version="A",
    )
    noisy_rec = noisy_sum.document_records[0]

    # Denominators remain strictly invariant despite duplicate + hallucinated SKUs.
    assert noisy_rec.applicable_fields == clean_rec.applicable_fields
    assert (
        noisy_rec.explicit_applicable_fields == clean_rec.explicit_applicable_fields
    )
    assert noisy_rec.correct_fields < clean_rec.correct_fields
    assert noisy_sum.unexpected_record_count == 1
    assert noisy_sum.ambiguous_record_count == 1
    pattern_ids = {p.pattern_id for p in noisy_sum.failure_patterns}
    assert "unexpected_or_hallucinated_record" in pattern_ids
    assert "ambiguous_duplicate_record" in pattern_ids


def test_compare_prompt_versions_pairs_only_shared_documents(tmp_path):
    of3_a = json.loads((FIXTURES_DIR / "OF-2025-0003.json").read_text(encoding="utf-8"))
    of3_a["elapsed_seconds"] = 5.0
    of8_a = json.loads((FIXTURES_DIR / "OF-2025-0008.json").read_text(encoding="utf-8"))
    of8_a["elapsed_seconds"] = 7.0

    of3_b = copy.deepcopy(of3_a)
    of3_b["prompt_version"] = "B"
    of3_b["elapsed_seconds"] = 3.5
    of3_b["response"]["usage"] = {"input_tokens": 1000, "output_tokens": 500}

    (tmp_path / "of3_a.json").write_text(json.dumps(of3_a), encoding="utf-8")
    (tmp_path / "of8_a.json").write_text(json.dumps(of8_a), encoding="utf-8")
    (tmp_path / "of3_b.json").write_text(json.dumps(of3_b), encoding="utf-8")

    sum_a = evaluate_saved_extractions(
        data_dir="data",
        results_dir=tmp_path,
        model=FIXTURE_MODEL,
        prompt_revision=FIXTURE_REVISION,
        prompt_version="A",
    )
    sum_b = evaluate_saved_extractions(
        data_dir="data",
        results_dir=tmp_path,
        model=FIXTURE_MODEL,
        prompt_revision=FIXTURE_REVISION,
        prompt_version="B",
    )

    paired = compare_prompt_versions(sum_a, sum_b)
    assert paired["paired_document_ids"] == ("OF-2025-0003",)
    assert paired["version_A"]["documents"] == 1
    assert paired["version_B"]["documents"] == 1
    assert paired["version_A"]["mean_elapsed_seconds"] == 5.0
    assert paired["version_B"]["mean_elapsed_seconds"] == 3.5
    assert paired["version_B"]["total_cost_usd"] == Decimal("0.0105")


def test_end_to_end_vs_truth_on_saved_fixtures():
    e2e = evaluate_end_to_end_vs_truth(
        data_dir="data",
        results_dir=FIXTURES_DIR,
        model=FIXTURE_MODEL,
        prompt_revision=FIXTURE_REVISION,
        prompt_version="A",
    )

    # Only F003 and F008 have all family documents present in tests/fixtures/extractions.
    # F008 has $5,292.00 recurring PLT-ENT overcharge + $2,500.00 missing credit = $7,792.00.
    assert e2e.evaluated_families == ("F003", "F008")
    assert e2e.blocked_families == {}
    assert e2e.true_planted_error_ids == ("E003", "E028")
    assert e2e.true_charge_exposure_by_currency == {"USD": Decimal("7792.00")}

    assert e2e.without_human_review.planted_errors_caught == 2
    assert e2e.without_human_review.missed_errors == ()
    assert e2e.without_human_review.false_alarm_count == 0
    assert e2e.without_human_review.quantified_charge_exposure_by_currency == {
        "USD": Decimal("7792.00")
    }
    assert e2e.without_human_review.unquantified_or_missed_charge_exposure_by_currency == {}

    assert e2e.without_human_review.detected_cause_identified == ("E003", "E028")
    assert e2e.without_human_review.detected_cause_unidentified == ()
    assert e2e.without_human_review.routed_to_review_not_detected == ()
    assert e2e.without_human_review.gross_family_exposure_gap_by_currency == {}

    assert e2e.with_human_review.mode == "simulated_perfect_review"
    assert e2e.with_human_review.planted_errors_caught == 2
    # Both F003 (unchanged annual cadence across AMD-0003-01) and F008 require no actionable review.
    assert e2e.with_human_review.families_sent_to_review == 0


def test_end_to_end_vs_truth_blocked_family_is_routed_not_caught(tmp_path):
    of8 = json.loads((FIXTURES_DIR / "OF-2025-0008.json").read_text(encoding="utf-8"))
    rnw8 = json.loads((FIXTURES_DIR / "RNW-0008-01.json").read_text(encoding="utf-8"))

    # Break evidence quote on RNW-0008-01 so F008 is blocked by the strict evidence gate.
    broken_rnw8 = copy.deepcopy(rnw8)
    payload = _unpack_response_json(broken_rnw8)
    payload["line_items"][0]["unit_price"]["quote"] = "Hallucinated quote"
    broken_rnw8["response"]["content"][0]["text"] = json.dumps(payload)

    (tmp_path / "OF-2025-0008.json").write_text(json.dumps(of8), encoding="utf-8")
    (tmp_path / "RNW-0008-01.json").write_text(json.dumps(broken_rnw8), encoding="utf-8")

    e2e = evaluate_end_to_end_vs_truth(
        data_dir="data",
        results_dir=tmp_path,
        model=FIXTURE_MODEL,
        prompt_revision=FIXTURE_REVISION,
        prompt_version="A",
    )

    assert e2e.evaluated_families == ("F008",)
    assert "F008" in e2e.blocked_families

    # Automatic mode: the blocked family's errors are routed to review, not caught
    # and not silently missed. $7,792.00 of modeled variance is unquantified.
    assert e2e.without_human_review.planted_errors_caught == 0
    assert set(e2e.without_human_review.routed_to_review_not_detected) == {"E003", "E028"}
    assert e2e.without_human_review.missed_errors == ()
    assert e2e.without_human_review.unquantified_or_missed_charge_exposure_by_currency == {
        "USD": Decimal("7792.00")
    }

    # Simulated perfect review: the family is sent to review, but its errors are
    # still "routed", not "caught". Exposure is recovered from REFERENCE data,
    # which models a perfect reviewer rather than measuring one.
    assert e2e.with_human_review.families_sent_to_review == 1
    assert e2e.with_human_review.planted_errors_caught == 0
    assert set(e2e.with_human_review.routed_to_review_not_detected) == {"E003", "E028"}
    assert e2e.with_human_review.missed_errors == ()
    assert e2e.with_human_review.unquantified_or_missed_charge_exposure_by_currency == {}


def test_batch_extraction_cli_defaults_to_safe_dry_run(monkeypatch, capsys, tmp_path):
    # Ensure load_api_key is never touched during dry run.
    def _forbid_api_key():
        raise AssertionError("load_api_key must not be called in dry-run mode")

    monkeypatch.setattr(run_batch_extraction, "load_api_key", _forbid_api_key)

    run_batch_extraction.main(
        [
            "--version",
            "A",
            "--families",
            "F003",
            "--results-dir",
            str(tmp_path),
        ]
    )
    out = capsys.readouterr().out
    assert "Documents selected: 2" in out
    assert "Planned to run:   2" in out
    assert "DRY RUN: No API requests were sent." in out

    with pytest.raises(ValueError, match="--limit must be at least 1"):
        run_batch_extraction.main(["--version", "A", "--limit", "0"])


def test_evaluate_saved_cli_scores_parsed_extraction_when_strict_conversion_blocks(
    capsys,
):
    # OF-2025-0003 has null unstated discounts (strict_conversion_passed=False)
    # but valid schema parsing (parse_passed=True); CLI must still score its fields.
    evaluate_saved.main(
        [
            "OF-2025-0003",
            "--revision",
            FIXTURE_REVISION,
            "--model",
            FIXTURE_MODEL,
            "--results-dir",
            str(FIXTURES_DIR),
        ]
    )
    out = capsys.readouterr().out
    assert "Parse passed: True" in out
    assert "Strict conversion passed: False" in out
    assert "Strict conversion note:" in out
    assert "Quotes found: 16/16" in out
    assert "Document fields:" in out
    assert "Field scoring unavailable" not in out


def test_unquantified_mismatch_routes_family_for_actionable_review(tmp_path):
    # Corrupt RNW-0008-01 PLT-ENT discount_percent to null so E003 unit_price
    # mismatch is still detected automatically, while its exposure becomes unknown
    # and routes F008 for human review to quantify variance.
    of8 = json.loads((FIXTURES_DIR / "OF-2025-0008.json").read_text(encoding="utf-8"))
    rnw8 = json.loads((FIXTURES_DIR / "RNW-0008-01.json").read_text(encoding="utf-8"))
    payload = _unpack_response_json(rnw8)
    payload["line_items"][0]["discount_percent"] = None
    rnw8["response"]["content"][0]["text"] = json.dumps(payload)

    (tmp_path / "OF-2025-0008.json").write_text(json.dumps(of8), encoding="utf-8")
    (tmp_path / "RNW-0008-01.json").write_text(json.dumps(rnw8), encoding="utf-8")

    e2e = evaluate_end_to_end_vs_truth(
        data_dir="data",
        results_dir=tmp_path,
        model=FIXTURE_MODEL,
        prompt_revision=FIXTURE_REVISION,
        prompt_version="A",
    )
    assert e2e.without_human_review.planted_errors_caught == 2
    assert e2e.without_human_review.quantified_charge_exposure_by_currency == {
        "USD": Decimal("2500.00")
    }
    assert e2e.with_human_review.families_sent_to_review == 1
    assert e2e.with_human_review.quantified_charge_exposure_by_currency == {
        "USD": Decimal("7792.00")
    }


def test_evaluate_day4_markdown_report_contains_no_hardcoded_batch_prose():
    md = evaluate_day4.build_markdown_report(
        model=FIXTURE_MODEL,
        revision=FIXTURE_REVISION,
        results_dir=str(FIXTURES_DIR),
    )

    assert "- **Prompt A documents evaluated:** `5` of `125`" in md
    assert "14 amendment" not in md
    assert "65` to `79" not in md
    assert "65 to 79" not in md
    assert "single homogeneous failure mode" not in md
    assert "No true field/record extraction errors were observed in this batch." in md


def test_fresh_clone_snapshot_fallback_reproduces_day4_report_and_cli(
    monkeypatch, capsys, tmp_path
):
    missing_default_dir = str(tmp_path / "missing_results_extractions")
    monkeypatch.setattr(evaluation_mod, "DEFAULT_RESULTS_DIR", missing_default_dir)
    monkeypatch.setattr(evaluate_day4, "DEFAULT_RESULTS_DIR", missing_default_dir)
    monkeypatch.setattr(evaluate_saved, "DEFAULT_RESULTS_DIR", missing_default_dir)

    md = evaluate_day4.build_markdown_report(
        model=FIXTURE_MODEL,
        revision=FIXTURE_REVISION,
        results_dir=missing_default_dir,
    )
    assert "- **Prompt A documents evaluated:** `125` of `125`" in md
    assert "- **Prompt B documents evaluated:** `5` of `125`" in md
    assert md == Path("reports/day4_evaluation.md").read_text(encoding="utf-8")

    evaluate_saved.main(
        [
            "OF-2025-0005",
            "--revision",
            FIXTURE_REVISION,
            "--model",
            FIXTURE_MODEL,
            "--results-dir",
            missing_default_dir,
        ]
    )
    out = capsys.readouterr().out
    assert out.count("Quotes found: 14/14") == 2
