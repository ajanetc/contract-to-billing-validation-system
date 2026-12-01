"""Regression tests for planted-error attribution and false-alarm rules.

These tests pin down the scoring rules agreed for the end-to-end evaluation:
- A detection counts only when SKU, field type and period all match.
- Schedule-only findings count separately as "cause unidentified".
- Blocked families and skipped fields are "routed to review", never "caught".
- Credits are matched on kind and amount.
- Only evidence/parse-gate failures block a family; other errors stop the run.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from contract_billing import evaluation as ev
from contract_billing.billing.comparison import ComparisonResult
from contract_billing.billing.exposure import FindingExposure
from contract_billing.billing.one_time_comparison import OneTimeFinding
from contract_billing.billing.schedule_adapter import ScheduleFinding

FIXTURES_DIR = "tests/fixtures/extractions"
FIXTURE_MODEL = "claude-sonnet-4-6"
FIXTURE_REVISION = "relative-and-discount-v2"

SETUP_BY_ID = {
    "S0028": {
        "setup_id": "S0028", "family_id": "F008", "sku": "PLT-ENT",
        "start_date": "2026-09-01", "end_date": "2027-08-31",
    },
    "S0102": {
        "setup_id": "S0102", "family_id": "F029", "sku": "PLT-ENT",
        "start_date": "2025-12-31", "end_date": "2026-11-30",
    },
}

PRICE_ERR = {
    "error_id": "E003", "error_type": "price_mismatch", "family_id": "F008",
    "target_id": "S0028", "sku": "PLT-ENT", "field": "unit_price",
    "expected": "4410.00", "configured": "4851.00",
}
START_ERR = {
    "error_id": "E016", "error_type": "start_date_mismatch", "family_id": "F029",
    "target_id": "S0102", "sku": "PLT-ENT", "field": "start_date",
    "expected": "2025-12-01", "configured": "2025-12-31",
}
CREDIT_ERR = {
    "error_id": "E028", "error_type": "credit_not_applied", "family_id": "F008",
    "target_id": "T0007", "sku": "", "field": "amount",
    "expected": "-2500.00", "configured": "",
}


def _rec(sku, start, end, field, status="mismatch", family_id="F008"):
    return ComparisonResult(
        family_id=family_id, sku=sku, start_date=start, end_date=end,
        field=field, status=status, expected=None, actual=None,
    )


def _sched(sku, start, end, status="mismatch"):
    return ScheduleFinding(
        family_id="F008", sku=sku, period_start=start, period_end=end,
        status=status, expected_amount=None, actual_amount=None,
        variance=None, currency="USD",
    )


def _ot(kind, field, status="mismatch", expected="present", actual="missing"):
    return OneTimeFinding(
        family_id="F008", kind=kind, description="Some credit", field=field,
        status=status, expected=expected, actual=actual,
    )


def _exp(expected_amount, actual_amount=Decimal("0.00")):
    if expected_amount is None:
        return FindingExposure(
            finding_kind="one_time", currency="USD", expected_amount=None,
            actual_amount=None, variance=None, exposure=None, basis="unknown",
        )
    return FindingExposure(
        finding_kind="one_time", currency="USD",
        expected_amount=expected_amount, actual_amount=actual_amount,
        variance=actual_amount - expected_amount,
        exposure=abs(actual_amount - expected_amount), basis="one_time_amount",
    )


def _report(recurring=(), schedule=(), one_time=(), skipped=()):
    return SimpleNamespace(
        recurring_findings=list(recurring),
        schedule_findings=tuple(schedule),
        one_time_findings=[f for f, _ in one_time],
        one_time_exposures=tuple(e for _, e in one_time),
        skipped_recurring_fields=tuple(skipped),
    )


def _classify(err, report, include_review=False, routed=False):
    return ev.classify_planted_error(
        err, report, include_review=include_review, setup_by_id=SETUP_BY_ID,
        family_routed_to_review=routed,
    )


# --- Recurring errors -------------------------------------------------------

def test_matching_sku_field_and_period_is_cause_identified():
    rep = _report(recurring=[
        _rec("PLT-ENT", date(2026, 9, 1), date(2027, 8, 31), "unit_price")
    ])
    assert _classify(PRICE_ERR, rep) == ev.DETECTED_CAUSE_IDENTIFIED


def test_finding_outside_error_period_does_not_count():
    # Same SKU and field, but in the original term, not the renewal.
    rep = _report(recurring=[
        _rec("PLT-ENT", date(2025, 9, 1), date(2026, 8, 31), "unit_price")
    ])
    assert _classify(PRICE_ERR, rep) == ev.MISSED


def test_finding_on_wrong_field_does_not_count():
    rep = _report(recurring=[
        _rec("PLT-ENT", date(2026, 9, 1), date(2027, 8, 31), "discount_percent")
    ])
    assert _classify(PRICE_ERR, rep) == ev.MISSED


def test_schedule_only_finding_is_cause_unidentified():
    rep = _report(schedule=[_sched("PLT-ENT", date(2026, 9, 1), date(2027, 8, 31))])
    assert _classify(PRICE_ERR, rep) == ev.DETECTED_CAUSE_UNIDENTIFIED


def test_schedule_finding_on_other_period_does_not_count():
    rep = _report(schedule=[_sched("PLT-ENT", date(2025, 9, 1), date(2025, 11, 30))])
    assert _classify(PRICE_ERR, rep) == ev.MISSED


def test_needs_review_counts_only_in_simulated_review_mode():
    rep = _report(recurring=[
        _rec("PLT-ENT", date(2026, 9, 1), date(2027, 8, 31), "unit_price",
             status="needs_review")
    ])
    assert _classify(PRICE_ERR, rep, include_review=False) == ev.MISSED
    assert _classify(PRICE_ERR, rep, include_review=True) == ev.DETECTED_CAUSE_IDENTIFIED


def test_start_date_window_includes_correct_start_before_configured_start():
    # Correct start 2025-12-01 is before the configured row starts (2025-12-31).
    rep = _report(recurring=[
        _rec("PLT-ENT", date(2025, 12, 1), date(2025, 12, 30), "coverage",
             family_id="F029")
    ])
    assert _classify(START_ERR, rep) == ev.DETECTED_CAUSE_IDENTIFIED


def test_skipped_field_is_routed_not_detected():
    rep = _report(skipped=["unit_price"])
    assert _classify(PRICE_ERR, rep) == ev.ROUTED_TO_REVIEW
    assert _classify(PRICE_ERR, rep, include_review=True) == ev.ROUTED_TO_REVIEW


def test_blocked_family_is_routed_not_detected():
    assert _classify(PRICE_ERR, None) == ev.ROUTED_TO_REVIEW
    assert _classify(PRICE_ERR, None, include_review=True) == ev.ROUTED_TO_REVIEW


def test_undetected_error_in_reviewed_family_is_routed():
    assert _classify(PRICE_ERR, _report(), include_review=True, routed=True) == (
        ev.ROUTED_TO_REVIEW
    )
    assert _classify(PRICE_ERR, _report(), include_review=True, routed=False) == ev.MISSED


def test_unknown_target_row_raises():
    bad = dict(PRICE_ERR, target_id="S9999")
    with pytest.raises(ValueError, match="unknown setup row"):
        _classify(bad, _report())


# --- Credits ---------------------------------------------------------------

def test_missing_credit_with_matching_amount_is_cause_identified():
    rep = _report(one_time=[(_ot("credit", "coverage"), _exp(Decimal("-2500.00")))])
    assert _classify(CREDIT_ERR, rep) == ev.DETECTED_CAUSE_IDENTIFIED


def test_credit_finding_with_different_amount_does_not_count():
    rep = _report(one_time=[(_ot("credit", "coverage"), _exp(Decimal("-1200.00")))])
    assert _classify(CREDIT_ERR, rep) == ev.MISSED


def test_extra_configured_credit_does_not_count_as_missing_credit():
    extra = _ot("credit", "coverage", expected="missing", actual="present")
    rep = _report(one_time=[(extra, _exp(Decimal("0.00"), Decimal("-2500.00")))])
    assert _classify(CREDIT_ERR, rep) == ev.MISSED


def test_fee_finding_does_not_count_for_credit():
    rep = _report(one_time=[(_ot("fee", "coverage"), _exp(Decimal("2500.00")))])
    assert _classify(CREDIT_ERR, rep) == ev.MISSED


def test_credit_needs_review_without_amount_is_cause_unidentified_in_review_mode():
    rep = _report(one_time=[
        (_ot("credit", "coverage", status="needs_review"), _exp(None))
    ])
    assert _classify(CREDIT_ERR, rep, include_review=False) == ev.MISSED
    assert _classify(CREDIT_ERR, rep, include_review=True) == (
        ev.DETECTED_CAUSE_UNIDENTIFIED
    )


# --- False alarms ----------------------------------------------------------

def test_unexplained_recurring_mismatch_is_a_false_alarm():
    rep = _report(recurring=[
        _rec("SUP-PREM", date(2026, 9, 1), date(2027, 8, 31), "unit_price")
    ])
    assert ev.count_false_alarms(rep, [PRICE_ERR], SETUP_BY_ID, [], []) == 1


def test_finding_explained_by_planted_error_is_not_a_false_alarm():
    rep = _report(recurring=[
        _rec("PLT-ENT", date(2026, 9, 1), date(2027, 8, 31), "unit_price")
    ])
    assert ev.count_false_alarms(rep, [PRICE_ERR], SETUP_BY_ID, [], []) == 0


def test_reference_mismatch_with_shifted_dates_is_not_a_false_alarm():
    # Pipeline split the period at a slightly different date than the reference.
    found = _rec("SUP-PREM", date(2026, 3, 2), date(2026, 8, 31), "quantity")
    ref = _rec("SUP-PREM", date(2026, 3, 1), date(2026, 8, 31), "quantity")
    rep = _report(recurring=[found])
    assert ev.count_false_alarms(rep, [], SETUP_BY_ID, [ref], []) == 0


def test_each_unexplained_schedule_finding_counts():
    rep = _report(schedule=[
        _sched("SUP-PREM", date(2026, 9, 1), date(2026, 11, 30)),
        _sched("SUP-PREM", date(2026, 12, 1), date(2027, 2, 28)),
    ])
    assert ev.count_false_alarms(rep, [], SETUP_BY_ID, [], []) == 2


def test_needs_review_findings_are_workload_not_false_alarms():
    rep = _report(
        recurring=[_rec("SUP-PREM", date(2026, 9, 1), date(2027, 8, 31),
                        "discount_percent", status="needs_review")],
        one_time=[(_ot("credit", "charge_date", status="needs_review"), _exp(None))],
    )
    assert ev.count_false_alarms(rep, [], SETUP_BY_ID, [], []) == 0
    assert ev.count_review_findings(rep) == 2


# --- Exposure gaps ---------------------------------------------------------

def test_gross_family_gap_does_not_let_families_offset():
    true_by_fam = {"F1": {"USD": Decimal("100.00")}, "F2": {"USD": Decimal("0.00")}}
    found_by_fam = {"F1": {"USD": Decimal("0.00")}, "F2": {"USD": Decimal("100.00")}}
    assert ev._gross_family_gap(true_by_fam, found_by_fam) == {"USD": Decimal("200.00")}


# --- Blocking rules (pipeline stubbed; no PDFs or API calls) -----------------

def _run(monkeypatch, outcome):
    def _stub(**kwargs):
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(ev, "read_pdf_pages", lambda path: {})
    monkeypatch.setattr(ev, "validate_family_extractions", _stub)
    return ev.evaluate_end_to_end_vs_truth(
        data_dir="data", results_dir=FIXTURES_DIR, model=FIXTURE_MODEL,
        prompt_revision=FIXTURE_REVISION, prompt_version="A",
        family_ids=["F008"],
    )


def test_evidence_gate_failure_blocks_and_routes(monkeypatch):
    blocked_rep = SimpleNamespace(
        status="blocked_evidence",
        status_reason="Evidence check failed for X: 1 quote(s) not found on stated page",
    )
    e2e = _run(monkeypatch, blocked_rep)
    assert "F008" in e2e.blocked_families
    assert "Evidence check failed" in e2e.blocked_families["F008"]
    for mode in (e2e.without_human_review, e2e.with_human_review):
        assert mode.planted_errors_caught == 0
        assert set(mode.routed_to_review_not_detected) == {"E003", "E028"}
        assert mode.missed_errors == ()


def test_other_errors_stop_the_evaluation(monkeypatch):
    with pytest.raises(ValueError, match="unexpected bug"):
        _run(monkeypatch, ValueError("unexpected bug"))
    with pytest.raises(KeyError):
        _run(monkeypatch, KeyError("missing"))


def test_selected_family_without_saved_extractions_raises():
    with pytest.raises(ValueError, match="lack saved extractions"):
        ev.evaluate_end_to_end_vs_truth(
            data_dir="data", results_dir=FIXTURES_DIR, model=FIXTURE_MODEL,
            prompt_revision=FIXTURE_REVISION, prompt_version="A",
            family_ids=["F001"],
        )

